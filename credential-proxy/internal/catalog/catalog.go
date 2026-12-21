package catalog

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/config"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/kube"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/oauth"
	"go.yaml.in/yaml/v3"
)

const pollInterval = 30 * time.Second
const requestTimeout = 5 * time.Second

var profileID = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,17}[a-z0-9])?$`)

type Reader struct {
	fetch func(context.Context) (kube.CatalogSnapshot, error)
	store *config.Store
}

func New(fetch func(context.Context) (kube.CatalogSnapshot, error), store *config.Store) *Reader {
	return &Reader{fetch: fetch, store: store}
}

func (r *Reader) Run(ctx context.Context) {
	ticker := time.NewTicker(pollInterval)
	defer ticker.Stop()
	for {
		r.refresh(ctx)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (r *Reader) refresh(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, requestTimeout)
	defer cancel()
	snapshot, err := r.fetch(ctx)
	if err != nil {
		r.store.CatalogFailed()
		log.Printf("event=provider-catalog status=read-failed error=%s", err)
		return
	}
	profiles, err := decode(snapshot)
	if err != nil {
		r.store.CatalogFailed()
		log.Printf("event=provider-catalog status=invalid-snapshot error=%s", err)
		return
	}
	previous := r.store.CatalogStatus()
	r.store.SetCatalog(snapshot.Revision, profiles)
	if previous.Revision != snapshot.Revision || previous.Stale {
		log.Printf("event=provider-catalog status=loaded revision=%q profiles=%d", snapshot.Revision, len(profiles))
	}
}

type profileYAML struct {
	ID          string
	Credentials []struct {
		Name    string
		Refresh *refreshYAML
	}
	Endpoints []struct {
		Host  string
		Port  int
		Ports []int
	}
}

type refreshYAML struct {
	Strategy      string
	TokenURL      string `yaml:"token_url"`
	RefreshBefore *int   `yaml:"refresh_before_seconds"`
	MaxLifetime   *int   `yaml:"max_lifetime_seconds"`
	Scopes        []string
	Additional    []yaml.Node `yaml:"additional_outputs"`
	Material      []struct {
		Name     string
		Required bool
	}
}

func decode(snapshot kube.CatalogSnapshot) (map[string]config.Profile, error) {
	var shippedIDs []string
	if err := json.Unmarshal([]byte(snapshot.Shipped), &shippedIDs); err != nil || shippedIDs == nil {
		return nil, fmt.Errorf("missing or invalid shipped provider profile annotation")
	}
	shipped := make(map[string]bool, len(shippedIDs))
	for _, id := range shippedIDs {
		if _, exists := snapshot.Data[id+".yaml"]; !exists || !profileID.MatchString(id) || shipped[id] {
			return nil, fmt.Errorf("invalid shipped profile ID in catalog annotation")
		}
		shipped[id] = true
	}
	profiles := make(map[string]config.Profile)
	for name, raw := range snapshot.Data {
		id, yamlFile := strings.CutSuffix(name, ".yaml")
		if !yamlFile || !profileID.MatchString(id) || id == "build" {
			return nil, fmt.Errorf("invalid catalog key %q", name)
		}
		var record profileYAML
		decoder := yaml.NewDecoder(strings.NewReader(raw))
		if decoder.Decode(&record) != nil || record.ID != id || decoder.Decode(new(yaml.Node)) != io.EOF {
			return nil, fmt.Errorf("invalid profile document %q", name)
		}
		profile := config.Profile{DeploymentOwned: !shipped[id], Refresh: make(map[string]oauth.Refresh)}
		credentials := make(map[string]bool)
		for _, credential := range record.Credentials {
			if credential.Name == "" || credentials[credential.Name] {
				return nil, fmt.Errorf("invalid credential name in %q", name)
			}
			credentials[credential.Name] = true
			if spec, ok := oauthSpec(credential.Refresh); ok {
				profile.Refresh[credential.Name] = spec
			}
		}
		if len(credentials) > 0 {
			for _, endpoint := range record.Endpoints {
				if (len(endpoint.Ports) == 0 && endpoint.Port == 443) || slices.Contains(endpoint.Ports, 443) {
					if endpoint.Host == "" {
						return nil, fmt.Errorf("missing endpoint host in %q", name)
					}
					profile.Hosts = append(profile.Hosts, endpoint.Host)
				}
			}
		}
		profiles[id] = profile
	}
	return profiles, nil
}

func oauthSpec(refresh *refreshYAML) (oauth.Refresh, bool) {
	if refresh == nil || refresh.Strategy != "oauth2_refresh_token" || len(refresh.Scopes) != 0 ||
		len(refresh.Additional) != 0 || refresh.RefreshBefore == nil || refresh.MaxLifetime == nil {
		return oauth.Refresh{}, false
	}
	material := make(map[string]bool)
	for _, entry := range refresh.Material {
		switch entry.Name {
		case "client_id", "client_secret", "refresh_token":
			if material[entry.Name] {
				return oauth.Refresh{}, false
			}
			material[entry.Name] = true
		default:
			if entry.Required {
				return oauth.Refresh{}, false
			}
		}
	}
	if len(material) != 3 {
		return oauth.Refresh{}, false
	}
	return oauth.Refresh{Strategy: refresh.Strategy, TokenURL: refresh.TokenURL,
		RefreshBeforeSeconds: *refresh.RefreshBefore, MaxLifetimeSeconds: *refresh.MaxLifetime,
		Material: oauth.Material{ClientID: "client_id", ClientSecret: "client_secret", RefreshToken: "refresh_token"}}, true
}
