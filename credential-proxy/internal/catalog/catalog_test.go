package catalog

import (
	"context"
	"encoding/base64"
	"errors"
	"net"
	"os"
	"path/filepath"
	"slices"
	"sync/atomic"
	"testing"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/catalog/wire"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/config"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/durationpb"
)

type interceptor struct {
	wire.UnimplementedGatewayInterceptorServer
	snapshot atomic.Pointer[wire.ProviderProfileSnapshot]
}

func (i *interceptor) SnapshotProviderProfiles(context.Context, *wire.ProviderProfileSnapshotRequest) (*wire.ProviderProfileSnapshot, error) {
	snapshot := i.snapshot.Load()
	if snapshot == nil {
		return nil, status.Error(codes.Unavailable, "interceptor unavailable")
	}
	return snapshot, nil
}

func TestSnapshotRPCReplacesWholeCatalogAndSurvivesOutage(t *testing.T) {
	root := t.TempDir()
	policy := filepath.Join(root, "config.json")
	if err := os.WriteFile(policy, []byte(`{"markerPrefix":"saw-cred","allowHosts":["one.example.test","two.example.test"],"bindings":[{"secret":"site","key":"api_key","providers":["site-model"]}]}`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(root, "site"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "site", "api_key"), []byte("synthetic-key"), 0600); err != nil {
		t.Fatal(err)
	}
	store, err := config.New(policy, root)
	if err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	backend := &interceptor{}
	wire.RegisterGatewayInterceptorServer(server, backend)
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(server.Stop)
	reader, err := New("http://"+listener.Addr().String(), store)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = reader.Close() })
	ctx := context.Background()
	reader.refresh(ctx)
	if _, bindings, err := store.Snapshot(); !errors.Is(err, config.ErrCatalogUnavailable) || len(bindings) != 0 {
		t.Fatal("cold start served a binding")
	}
	push := func(revision, hostname string) {
		backend.snapshot.Store(&wire.ProviderProfileSnapshot{Revision: revision, Profiles: []*wire.ProviderProfile{{
			Id: "site-model", Endpoints: []*wire.NetworkEndpoint{{Host: hostname, Port: 443}, {Host: "excluded.example.test", Ports: []uint32{8443}}},
			Credentials: []*wire.ProviderProfileCredential{{Name: "api_key"}},
		}}})
		reader.refresh(ctx)
	}
	check := func(revision, host string, stale bool) {
		t.Helper()
		_, bindings, err := store.Snapshot()
		if err != nil || len(bindings) != 1 || !slices.Equal(bindings[0].Hosts, []string{host}) {
			t.Fatalf("unexpected bindings: %v %v", bindings, err)
		}
		if got := store.CatalogStatus(); got.Revision != revision || got.Stale != stale {
			t.Fatalf("unexpected catalog status: %+v", got)
		}
	}
	push("one", "one.example.test")
	check("one", "one.example.test", false)
	backend.snapshot.Store(nil)
	reader.refresh(ctx)
	check("one", "one.example.test", true)
	backend.snapshot.Store(&wire.ProviderProfileSnapshot{Profiles: []*wire.ProviderProfile{{Id: "site-model"}}})
	reader.refresh(ctx)
	check("one", "one.example.test", true)
	push("two", "two.example.test")
	check("two", "two.example.test", false)
	backend.snapshot.Store(&wire.ProviderProfileSnapshot{Revision: "removed"})
	reader.refresh(ctx)
	if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 || store.CatalogStatus().Revision != "removed" {
		t.Fatal("empty new catalog did not remove the previous binding")
	}
}

func TestDecodeSnapshotEncodedByUpstreamSchema(t *testing.T) {
	encoded, err := os.ReadFile("testdata/upstream-snapshot.base64")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := base64.StdEncoding.DecodeString(string(encoded))
	if err != nil {
		t.Fatal(err)
	}
	var snapshot wire.ProviderProfileSnapshot
	if err := proto.Unmarshal(raw, &snapshot); err != nil {
		t.Fatal(err)
	}
	profiles, err := decode(&snapshot)
	profile := profiles["gmail"]
	refresh := profile.Refresh["access_token"]
	if err != nil || snapshot.Revision != "upstream-v0.1.10" ||
		!slices.Equal(profile.Hosts, []string{"gmail.googleapis.com", "www.googleapis.com"}) ||
		len(profile.Refresh) != 1 || refresh.TokenURL != "https://oauth2.googleapis.com/token" ||
		refresh.RefreshBeforeSeconds != 300 || refresh.MaxLifetimeSeconds != 3600 {
		t.Fatalf("upstream snapshot mismatch: %+v %v", profile, err)
	}
}

func TestOAuthMappingAndEndpointPorts(t *testing.T) {
	for _, test := range []struct {
		profile, key, url string
		before, max       int
	}{
		{"gmail", "access_token", "https://oauth2.googleapis.com/token", 300, 3600},
		{"slack", "api_token", "https://slack.com/api/oauth.v2.access", 600, 43200},
	} {
		refresh := &wire.ProviderCredentialRefresh{
			Strategy: wire.ProviderCredentialRefreshStrategy_PROVIDER_CREDENTIAL_REFRESH_STRATEGY_OAUTH2_REFRESH_TOKEN,
			TokenUrl: test.url, RefreshBefore: durationpb.New(time.Duration(test.before) * time.Second),
			MaxLifetime: durationpb.New(time.Duration(test.max) * time.Second), Material: []*wire.ProviderCredentialRefreshMaterial{
				{Name: "client_id"}, {Name: "client_secret"}, {Name: "refresh_token"},
			},
		}
		record := &wire.ProviderProfile{Id: test.profile, Credentials: []*wire.ProviderProfileCredential{{Name: test.key, Refresh: refresh}},
			Endpoints: []*wire.NetworkEndpoint{{Host: "wrong.example.test", Port: 443, Ports: []uint32{8443}}, {Host: "right.example.test", Ports: []uint32{443}}},
		}
		profiles, err := decode(&wire.ProviderProfileSnapshot{Revision: "revision", Profiles: []*wire.ProviderProfile{record}})
		profile := profiles[test.profile]
		spec := profile.Refresh[test.key]
		if err != nil || spec.TokenURL != test.url || spec.RefreshBeforeSeconds != test.before || spec.MaxLifetimeSeconds != test.max ||
			spec.Material.RefreshToken != "refresh_token" || !slices.Equal(profile.Hosts, []string{"right.example.test"}) {
			t.Fatalf("%s mapping mismatch: %+v %v", test.profile, spec, err)
		}
		refresh.MaxLifetime = nil
		if _, ok := oauthSpec(refresh); ok {
			t.Fatal("incomplete OAuth refresh accepted")
		}
	}
}
