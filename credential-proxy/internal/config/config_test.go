package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/oauth"
)

func newStore(t *testing.T, policy Policy) (*Store, func(string, string)) {
	t.Helper()
	root := t.TempDir()
	write := func(path, value string) {
		t.Helper()
		absolute := filepath.Join(root, path)
		if err := os.MkdirAll(filepath.Dir(absolute), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(absolute, []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
	}
	policy.MarkerPrefix = "saw-cred"
	raw, err := json.Marshal(policy)
	if err != nil {
		t.Fatal(err)
	}
	write("config.json", string(raw))
	store, err := New(filepath.Join(root, "config.json"), root)
	if err != nil {
		t.Fatal(err)
	}
	return store, write
}

func TestSharedSecretKeepsExistingProviderRules(t *testing.T) {
	store, write := newStore(t, Policy{
		AllowHosts: []string{"plain-*.example.test"},
		Bindings: []Binding{{Secret: "inference", Key: "api_key",
			Providers: []string{"nvidia", "build", "openai", "custom-inference"}}},
	})
	write("inference/api_key", "test-key")
	write("inference/url", "https://url-only.example.test/v1")
	store.SetCatalog("initial", map[string]Profile{
		"nvidia": {Hosts: []string{"api.example.test"}},
		"openai": {Hosts: []string{"other.example.test"}},
	})
	for _, test := range []struct {
		provider string
		hosts    []string
	}{
		{"", []string{"api.example.test", "other.example.test", "url-only.example.test"}},
		{"unbound", nil}, {"build", []string{"api.example.test", "url-only.example.test"}},
		{"nvidia", []string{"api.example.test", "url-only.example.test"}},
		{"custom-inference", []string{"url-only.example.test"}},
	} {
		write("inference/provider", test.provider)
		policy, bindings, err := store.Snapshot()
		if test.hosts == nil {
			if err == nil || len(bindings) != 0 {
				t.Fatalf("provider %q must not bind: %v", test.provider, err)
			}
			continue
		}
		if err != nil || len(bindings) != 1 || !slices.Equal(bindings[0].Hosts, test.hosts) {
			t.Fatalf("provider %q: expected %v, got %v %v", test.provider, test.hosts, bindings, err)
		}
		if !Allowed("url-only.example.test", policy, bindings) || !Allowed("plain-api.example.test", policy, bindings) ||
			Allowed("deep.plain-api.example.test", policy, bindings) {
			t.Fatalf("provider %q: bound host or allowlist wildcard rules changed", test.provider)
		}
	}
	write("inference/url", "https://url-only.example.test:8443/v1")
	if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
		t.Fatal("custom HTTPS port other than 443 was accepted")
	}
}

func TestSnapshotFollowsSecretRotation(t *testing.T) {
	store, write := newStore(t, Policy{AllowHosts: []string{"api.example.test"}, Bindings: []Binding{
		{Secret: "inference", Key: "api_key", Providers: []string{"nvidia", "build"}},
	}})
	store.SetCatalog("initial", map[string]Profile{"nvidia": {Hosts: []string{"api.example.test"}}})
	for _, key := range []string{"first-key", "rotated-key", ""} {
		write("inference/api_key", key)
		_, bindings, err := store.Snapshot()
		if key == "" {
			if len(bindings) != 0 || err == nil {
				t.Fatal("empty key must invalidate its binding")
			}
		} else if err != nil || len(bindings) != 1 || bindings[0].Value != key {
			t.Fatalf("unexpected snapshot: %v %v", bindings, err)
		}
	}
}

func TestDeploymentProfilesBindOnlyToSecretURL(t *testing.T) {
	catalogHosts := []string{"catalog.example.test", "second-catalog.example.test"}
	store, write := newStore(t, Policy{AllowHosts: catalogHosts, Bindings: []Binding{
		{Secret: "inference", Key: "api_key", Providers: []string{"custom-inference", "another-inference"}},
	}})
	deployment := Profile{DeploymentOwned: true, Hosts: catalogHosts}
	store.SetCatalog("initial", map[string]Profile{"custom-inference": deployment, "another-inference": deployment})
	write("inference/api_key", "test-key")
	for _, provider := range []string{"custom-inference", "another-inference", ""} {
		write("inference/provider", provider)
		write("inference/url", "https://secret-url.example.test:443/v1")
		_, bindings, err := store.Snapshot()
		if err != nil || len(bindings) != 1 || !slices.Equal(bindings[0].Hosts, []string{"secret-url.example.test"}) ||
			bindings[0].SecretURLHost != "secret-url.example.test" {
			t.Fatalf("provider %q did not bind only to the Secret URL: %v %v", provider, bindings, err)
		}
		write("inference/url", "")
		if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
			t.Fatalf("provider %q bound without the Secret URL", provider)
		}
	}
}

func TestKeylessHTTPDoesNotRequireAnInterceptBinding(t *testing.T) {
	store, write := newStore(t, Policy{Bindings: []Binding{{Secret: "inference", Key: "api_key", Providers: []string{"custom-inference"}}}})
	store.SetCatalog("initial", nil)
	for _, key := range []string{"", "unused-key-for-keyless-provider"} {
		write("inference/api_key", key)
		write("inference/url", "http://models.example.test:8000/v1")
		if _, bindings, err := store.Snapshot(); err != nil || len(bindings) != 0 {
			t.Fatalf("keyless HTTP must work without binding: %v %v", bindings, err)
		}
	}
	write("inference/api_key", "")
	write("inference/url", "https://models.example.test/v1")
	if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
		t.Fatal("HTTPS requires a key")
	}
}

func TestEndpointWildcards(t *testing.T) {
	for _, test := range []struct {
		host, pattern string
		want          bool
	}{
		{"us-aiplatform.googleapis.com", "*-aiplatform.googleapis.com", true},
		{"us.east-aiplatform.googleapis.com", "*-aiplatform.googleapis.com", false},
		{"else.googleapis.com", "*-aiplatform.googleapis.com", false},
		{"a.example.test", "**.example.test", false},
		{"a.b.example.test", "**.example.test", false},
		{"example.test", "**.example.test", false},
		{"a.b.example.test", "a.**.example.test", false},
		{"api.us.example.test", "api.*.example.test", true},
		{"api.us-east.example.test", "api.us-*.example.test", true},
	} {
		if got := MatchHost(test.host, test.pattern); got != test.want {
			t.Fatalf("%s vs %s: got %t, want %t", test.host, test.pattern, got, test.want)
		}
	}
}

func TestCatalogExpiryAndRecovery(t *testing.T) {
	store, write := newStore(t, Policy{Bindings: []Binding{{Secret: "inference", Key: "api_key", Providers: []string{"nvidia"}}}})
	write("inference/api_key", "synthetic-key")
	now := time.Unix(1700000000, 0)
	store.now = func() time.Time { return now }
	profiles := map[string]Profile{"nvidia": {Hosts: []string{"api.example.test"}}}
	store.SetCatalog("same", profiles)
	store.CatalogFailed()
	now = now.Add(maxCatalogAge - time.Second)
	if _, bindings, err := store.Snapshot(); err != nil || len(bindings) != 1 || !store.CatalogStatus().Stale {
		t.Fatalf("warm outage should retain bindings before expiry: %v", err)
	}
	now = now.Add(time.Second)
	if _, bindings, err := store.Snapshot(); err != ErrCatalogUnavailable || len(bindings) != 0 {
		t.Fatalf("catalog at max age still served bindings: %v", err)
	}
	if status := store.CatalogStatus(); status.Available() || status.AgeSeconds != 120 || status.Revision != "same" {
		t.Fatalf("unexpected expired status: %+v", status)
	}
	store.SetCatalog("same", profiles)
	if status := store.CatalogStatus(); !status.Available() || status.Stale || status.AgeSeconds != 0 {
		t.Fatalf("same revision did not restore freshness: %+v", status)
	}
}

func TestRefreshBindingValidationAndMetadataOnlySnapshot(t *testing.T) {
	store, write := newStore(t, Policy{AllowHosts: []string{"oauth2.googleapis.com", "gmail.googleapis.com"}, Bindings: []Binding{
		{Secret: "gmail", Key: "access_token", Providers: []string{"gmail"}, Refresh: true},
	}})
	for _, key := range []string{"client_id", "client_secret", "refresh_token"} {
		write("gmail/"+key, "present")
	}
	spec := oauth.Refresh{Strategy: "oauth2_refresh_token", TokenURL: "https://oauth2.googleapis.com/token",
		RefreshBeforeSeconds: 300, MaxLifetimeSeconds: 3600, Material: oauth.Material{ClientID: "client_id", ClientSecret: "client_secret", RefreshToken: "refresh_token"}}
	apply := func(revision string, refresh oauth.Refresh) {
		store.SetCatalog(revision, map[string]Profile{"gmail": {
			Hosts: []string{"gmail.googleapis.com"}, Refresh: map[string]oauth.Refresh{"access_token": refresh},
		}})
	}
	apply("initial", spec)
	_, bindings, err := store.Snapshot()
	if err != nil || len(bindings) != 1 || bindings[0].Value != "" || bindings[0].Token == nil {
		t.Fatal("refresh snapshot must need no access_token file or HTTP request")
	}
	for _, key := range []string{"client_id", "client_secret", "refresh_token"} {
		write("gmail/"+key, "")
		if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
			t.Fatal("missing refresh material accepted")
		}
		write("gmail/"+key, "present")
	}
	for _, bad := range []string{"http://oauth2.googleapis.com/token", "https://oauth2.googleapis.com:8443/token", "https://user@oauth2.googleapis.com/token", "https://oauth2.googleapis.com/token?x=y", "https://oauth2.googleapis.com/token#fragment", "https://else.example.test/token", "https://oauth2..googleapis.com/token"} {
		invalid := spec
		invalid.TokenURL = bad
		apply(bad, invalid)
		if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
			t.Errorf("accepted invalid tokenURL %s", bad)
		}
	}
	for _, key := range []string{"../client_id", "..", "bad/key", ""} {
		invalid := spec
		invalid.Material.ClientID = key
		if validRefresh(Policy{AllowHosts: []string{"oauth2.googleapis.com"}}, invalid) {
			t.Error("accepted invalid material key")
		}
	}
	write("gmail/url", "https://gmail.googleapis.com/v1")
	store.SetCatalog("deployment", map[string]Profile{"gmail": {
		DeploymentOwned: true, Refresh: map[string]oauth.Refresh{"access_token": spec},
	}})
	if _, bindings, err := store.Snapshot(); err == nil || len(bindings) != 0 {
		t.Fatal("deployment refresh accepted a different issuer host, despite the Secret URL")
	}
	sameHost := spec
	sameHost.TokenURL = "https://gmail.googleapis.com/token"
	store.SetCatalog("same-host", map[string]Profile{"gmail": {
		DeploymentOwned: true, Refresh: map[string]oauth.Refresh{"access_token": sameHost},
	}})
	if _, bindings, err := store.Snapshot(); err != nil || len(bindings) != 1 || bindings[0].Token == nil {
		t.Fatalf("deployment refresh rejected its allowed Secret URL host: %v", err)
	}
	for _, limits := range [][2]int{{-1, 3600}, {3600, 3600}, {0, 86401}, {0, 0}} {
		invalid := spec
		invalid.RefreshBeforeSeconds, invalid.MaxLifetimeSeconds = limits[0], limits[1]
		if validRefresh(Policy{AllowHosts: []string{"oauth2.googleapis.com"}}, invalid) {
			t.Error("accepted invalid refresh lifetime")
		}
	}
}
