package catalog

import (
	"context"
	"errors"
	"log"
	"net/url"
	"slices"
	"strings"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/catalog/wire"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/config"
	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/oauth"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/durationpb"
)

const pollInterval = 30 * time.Second
const requestTimeout = 5 * time.Second

type Reader struct {
	client wire.GatewayInterceptorClient
	conn   *grpc.ClientConn
	store  *config.Store
}

func New(endpoint string, store *config.Store) (*Reader, error) {
	target, err := url.Parse(endpoint)
	if err != nil || target.Scheme != "http" || target.Hostname() == "" || target.Port() == "" ||
		target.User != nil || target.Path != "" || target.ForceQuery || target.RawQuery != "" || strings.Contains(endpoint, "#") {
		return nil, errors.New("SAW_GOVERNANCE_ENDPOINT must be an http://host:port governance Service endpoint")
	}
	conn, err := grpc.NewClient(target.Host, grpc.WithTransportCredentials(insecure.NewCredentials()), grpc.WithNoProxy())
	if err != nil {
		return nil, err
	}
	return &Reader{client: wire.NewGatewayInterceptorClient(conn), conn: conn, store: store}, nil
}

func (r *Reader) Close() error {
	return r.conn.Close()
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
	snapshot, err := r.client.SnapshotProviderProfiles(ctx, &wire.ProviderProfileSnapshotRequest{})
	if err != nil {
		r.store.CatalogFailed()
		log.Printf("event=provider-catalog status=rpc-failed code=%s", status.Code(err))
		return
	}
	profiles, err := decode(snapshot)
	if err != nil {
		r.store.CatalogFailed()
		log.Printf("event=provider-catalog status=invalid-snapshot error=%s", err)
		return
	}
	previous := r.store.CatalogStatus()
	r.store.SetCatalog(snapshot.GetRevision(), profiles)
	if previous.Revision != snapshot.GetRevision() || previous.Stale {
		log.Printf("event=provider-catalog status=loaded revision=%q profiles=%d", snapshot.GetRevision(), len(profiles))
	}
}

func decode(snapshot *wire.ProviderProfileSnapshot) (map[string]config.Profile, error) {
	if strings.TrimSpace(snapshot.GetRevision()) == "" {
		return nil, errors.New("missing revision")
	}
	profiles := make(map[string]config.Profile)
	seen := make(map[string]bool)
	for _, record := range snapshot.GetProfiles() {
		id := record.GetId()
		if id == "" || seen[id] {
			return nil, errors.New("empty or duplicate profile ID")
		}
		seen[id] = true
		profile := config.Profile{Refresh: make(map[string]oauth.Refresh)}
		credentials := make(map[string]bool)
		for _, credential := range record.GetCredentials() {
			name := credential.GetName()
			if name == "" || credentials[name] {
				return nil, errors.New("empty or duplicate profile credential name")
			}
			credentials[name] = true
			if spec, ok := oauthSpec(credential.GetRefresh()); ok {
				profile.Refresh[name] = spec
			}
		}
		if len(credentials) == 0 {
			continue
		}
		for _, endpoint := range record.GetEndpoints() {
			ports := endpoint.GetPorts()
			if (len(ports) == 0 && endpoint.GetPort() == 443) || slices.Contains(ports, 443) {
				if host := endpoint.GetHost(); host != "" {
					profile.Hosts = append(profile.Hosts, host)
				}
			}
		}
		profiles[id] = profile
	}
	return profiles, nil
}

func oauthSpec(refresh *wire.ProviderCredentialRefresh) (oauth.Refresh, bool) {
	if refresh.GetStrategy() != wire.ProviderCredentialRefreshStrategy_PROVIDER_CREDENTIAL_REFRESH_STRATEGY_OAUTH2_REFRESH_TOKEN ||
		len(refresh.GetScopes()) != 0 || len(refresh.GetAdditionalOutputs()) != 0 {
		return oauth.Refresh{}, false
	}
	before, beforeOK := seconds(refresh.GetRefreshBefore())
	lifetime, lifetimeOK := seconds(refresh.GetMaxLifetime())
	if !beforeOK || !lifetimeOK {
		return oauth.Refresh{}, false
	}
	material := make(map[string]bool)
	for _, entry := range refresh.GetMaterial() {
		switch name := entry.GetName(); name {
		case "client_id", "client_secret", "refresh_token":
			if material[name] {
				return oauth.Refresh{}, false
			}
			material[name] = true
		default:
			if entry.GetRequired() {
				return oauth.Refresh{}, false
			}
		}
	}
	if len(material) != 3 {
		return oauth.Refresh{}, false
	}
	return oauth.Refresh{Strategy: "oauth2_refresh_token", TokenURL: refresh.GetTokenUrl(),
		RefreshBeforeSeconds: before, MaxLifetimeSeconds: lifetime,
		Material: oauth.Material{ClientID: "client_id", ClientSecret: "client_secret", RefreshToken: "refresh_token"}}, true
}

func seconds(duration *durationpb.Duration) (int, bool) {
	if duration == nil || !duration.IsValid() || duration.Nanos != 0 || duration.Seconds < 0 || duration.Seconds > 86400 {
		return 0, false
	}
	return int(duration.Seconds), true
}
