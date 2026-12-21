package catalog

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/config"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/kube"
)

const inference = "id: custom-inference\ncredentials: [{name: api_key}]\nendpoints: [{host: ignored.example.test, port: 80}, {host: models.example.test, ports: [80, 443]}]\n"

func TestDecodeGovernanceProfiles(t *testing.T) {
	entries, err := filepath.Glob("../../../charts/governance-policy/profiles/*.yaml")
	if err != nil || len(entries) == 0 {
		t.Fatalf("no shipped profiles: %v", err)
	}
	data := map[string]string{"custom-inference.yaml": inference}
	var shipped []string
	for _, path := range entries {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		data[filepath.Base(path)] = string(raw)
		shipped = append(shipped, strings.TrimSuffix(filepath.Base(path), ".yaml"))
	}
	annotation, err := json.Marshal(shipped)
	if err != nil {
		t.Fatal(err)
	}
	snapshot := kube.CatalogSnapshot{Data: data, Shipped: string(annotation)}
	profiles, err := decode(snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if got := profiles["custom-inference"].Hosts; !slices.Equal(got, []string{"models.example.test"}) {
		t.Fatalf("wrong HTTPS hosts: %v", got)
	}
	if !profiles["custom-inference"].DeploymentOwned || profiles["gmail"].DeploymentOwned {
		t.Fatal("catalog did not distinguish deployment-owned and shipped profiles")
	}
	if spec := profiles["gmail"].Refresh["access_token"]; spec.TokenURL != "https://oauth2.googleapis.com/token" ||
		spec.MaxLifetimeSeconds != 3600 || spec.RefreshBeforeSeconds != 300 || spec.Material.RefreshToken != "refresh_token" {
		t.Fatalf("bad Gmail refresh metadata: %+v", spec)
	}
	for _, invalid := range []string{"", "null", `{"gmail":true}`, `["gmail","gmail"]`, `["not-present"]`} {
		if profiles, err := decode(kube.CatalogSnapshot{Data: data, Shipped: invalid}); err == nil || profiles != nil {
			t.Fatalf("invalid ownership annotation %q yielded a catalog", invalid)
		}
	}
	for _, invalid := range []string{
		"id: another-profile\n", inference + "---\nid: another-profile\n",
		"id: custom-inference\ncredentials: [{name: api_key}, {name: api_key}]\n", "id: [",
	} {
		data["custom-inference.yaml"] = invalid
		if profiles, err := decode(snapshot); err == nil || profiles != nil {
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
	reader := New(func(ctx context.Context) (kube.CatalogSnapshot, error) {
		deadline, ok := ctx.Deadline()
		if !ok || time.Until(deadline) > requestTimeout {
			t.Fatal("poll has no bounded deadline")
		}
		step++
		switch step {
		case 1:
			return kube.CatalogSnapshot{}, errors.New("unavailable")
		case 2:
			return kube.CatalogSnapshot{Revision: "10", Data: map[string]string{"custom-inference.yaml": inference}, Shipped: "[]"}, nil
		case 3:
			return kube.CatalogSnapshot{Revision: "11", Data: map[string]string{"custom-inference.yaml": "invalid"}, Shipped: "[]"}, nil
		default:
			return kube.CatalogSnapshot{Revision: "12", Data: map[string]string{"custom-inference.yaml": strings.ReplaceAll(inference, "models", "updated")}, Shipped: "[]"}, nil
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
