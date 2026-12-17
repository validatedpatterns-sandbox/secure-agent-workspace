package catalog

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/config"
)

const inference = "id: custom-inference\ncredentials: [{name: api_key}]\nendpoints: [{host: ignored.example.test, port: 80}, {host: models.example.test, ports: [80, 443]}]\n"

func TestDecodeGovernanceProfiles(t *testing.T) {
	entries, err := filepath.Glob("../../../charts/governance-policy/profiles/*.yaml")
	if err != nil || len(entries) == 0 {
		t.Fatalf("no shipped profiles: %v", err)
	}
	data := map[string]string{"custom-inference.yaml": inference}
	for _, path := range entries {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		data[filepath.Base(path)] = string(raw)
	}
	profiles, err := decode(data)
	if err != nil {
		t.Fatal(err)
	}
	if got := profiles["custom-inference"].Hosts; !slices.Equal(got, []string{"models.example.test"}) {
		t.Fatalf("wrong HTTPS hosts: %v", got)
	}
	if spec := profiles["gmail"].Refresh["access_token"]; spec.TokenURL != "https://oauth2.googleapis.com/token" ||
		spec.MaxLifetimeSeconds != 3600 || spec.RefreshBeforeSeconds != 300 || spec.Material.RefreshToken != "refresh_token" {
		t.Fatalf("bad Gmail refresh metadata: %+v", spec)
	}
	for _, invalid := range []string{
		"id: another-profile\n", inference + "---\nid: another-profile\n",
		"id: custom-inference\ncredentials: [{name: api_key}, {name: api_key}]\n", "id: [",
	} {
		data["custom-inference.yaml"] = invalid
		if profiles, err := decode(data); err == nil || profiles != nil {
			t.Fatalf("invalid document yielded a partial catalog: %v", err)
		}
	}
}

func TestPollRetainsGoodRevisionUntilRecovery(t *testing.T) {
	dir := t.TempDir()
	policy := filepath.Join(dir, "policy.json")
	if err := os.WriteFile(policy, []byte(`{"markerPrefix":"saw-cred","allowHosts":[],"bindings":[]}`), 0600); err != nil {
		t.Fatal(err)
	}
	store, err := config.New(policy, dir)
	if err != nil {
		t.Fatal(err)
	}
	var step int
	reader := New(func(ctx context.Context) (string, map[string]string, error) {
		deadline, ok := ctx.Deadline()
		if !ok || time.Until(deadline) > requestTimeout {
			t.Fatal("poll has no bounded deadline")
		}
		step++
		switch step {
		case 1:
			return "", nil, errors.New("unavailable")
		case 2:
			return "10", map[string]string{"custom-inference.yaml": inference}, nil
		case 3:
			return "11", map[string]string{"custom-inference.yaml": "invalid"}, nil
		default:
			return "12", map[string]string{"custom-inference.yaml": strings.ReplaceAll(inference, "models", "updated")}, nil
		}
	}, store)
	for _, want := range []struct {
		revision string
		stale    bool
	}{{"", true}, {"10", false}, {"10", true}, {"12", false}} {
		reader.refresh(context.Background())
		got := store.CatalogStatus()
		if got.Revision != want.revision || got.Stale != want.stale {
			t.Fatalf("wanted %v, got %+v", want, got)
		}
	}
}
