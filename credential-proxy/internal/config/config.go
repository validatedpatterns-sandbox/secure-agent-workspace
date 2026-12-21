package config

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/oauth"
)

// The ConfigMap contains policy, never credential values. The projected Secret
// files are read again for each request so kubelet's atomic symlink swaps are
// visible without restarting the proxy.
type Policy struct {
	MarkerPrefix string    `json:"markerPrefix"`
	AllowHosts   []string  `json:"allowHosts"`
	Bindings     []Binding `json:"bindings"`
}

type Binding struct {
	Refresh   bool     `json:"refresh,omitempty"`
	Secret    string   `json:"secret"`
	Key       string   `json:"key"`
	Providers []string `json:"providers"`
}

type Profile struct {
	Hosts           []string
	Refresh         map[string]oauth.Refresh
	DeploymentOwned bool
}

type CatalogStatus struct {
	Revision   string `json:"catalogRevision"`
	AgeSeconds int64  `json:"catalogAgeSeconds"`
	Stale      bool   `json:"catalogStale"`
}

const maxCatalogAge = 2 * time.Minute

func (status CatalogStatus) Available() bool {
	return status.Revision != "" && status.AgeSeconds < int64(maxCatalogAge/time.Second)
}

type Resolved struct {
	Token         func(context.Context) (string, error)
	Marker        string
	Secret        string
	Key           string
	Hosts         []string
	SecretURLHost string
	Value         string
}

type Store struct {
	Broker     *oauth.Broker
	path       string
	secretsDir string
	mu         sync.RWMutex
	policy     Policy
	profiles   map[string]Profile
	revision   string
	loadedAt   time.Time
	pollFailed bool
	now        func() time.Time
}

var ErrCatalogUnavailable = errors.New("credential catalog unavailable")

var nameRE = regexp.MustCompile(`^[a-z0-9][a-z0-9.-]*[a-z0-9]$|^[a-z0-9]$`)
var keyRE = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)
var dnsLabelRE = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`)

func New(path, secretsDir string) (*Store, error) {
	s := &Store{path: path, secretsDir: secretsDir, Broker: &oauth.Broker{}, now: time.Now}
	if err := s.Reload(); err != nil {
		return nil, err
	}
	return s, nil
}

func (s *Store) Reload() error {
	raw, err := os.ReadFile(s.path)
	if err != nil {
		return fmt.Errorf("read policy: %w", err)
	}
	var p Policy
	if err := json.Unmarshal(raw, &p); err != nil {
		return fmt.Errorf("decode policy: %w", err)
	}
	if p.MarkerPrefix == "" || !keyRE.MatchString(p.MarkerPrefix) {
		return errors.New("invalid marker prefix")
	}
	for _, h := range p.AllowHosts {
		if !validPattern(h) {
			return fmt.Errorf("invalid allow host %q", h)
		}
	}
	seen := map[string]bool{}
	for _, b := range p.Bindings {
		if !nameRE.MatchString(b.Secret) || !validKey(b.Key) || len(b.Providers) == 0 {
			return errors.New("invalid credential binding")
		}
		if b.Refresh && len(b.Providers) != 1 {
			return errors.New("refresh binding requires exactly one provider type")
		}
		marker := p.MarkerPrefix + "." + b.Secret + "." + b.Key
		if seen[marker] {
			return fmt.Errorf("duplicate credential binding %s", marker)
		}
		seen[marker] = true
		for _, typ := range b.Providers {
			if !nameRE.MatchString(typ) {
				return fmt.Errorf("invalid provider type %q", typ)
			}
		}
	}
	s.mu.Lock()
	s.policy = p
	s.mu.Unlock()
	return nil
}

func (s *Store) CatalogStatus() CatalogStatus {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.catalogStatus()
}

func (s *Store) catalogStatus() CatalogStatus {
	status := CatalogStatus{Revision: s.revision}
	if !s.loadedAt.IsZero() {
		status.AgeSeconds = int64(s.now().Sub(s.loadedAt) / time.Second)
	}
	status.Stale = s.pollFailed || !status.Available()
	return status
}

func (s *Store) SetCatalog(revision string, profiles map[string]Profile) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.profiles, s.revision, s.loadedAt, s.pollFailed = profiles, revision, s.now(), false
}

func (s *Store) CatalogFailed() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.pollFailed = true
}

func (s *Store) Snapshot() (Policy, []Resolved, error) {
	s.mu.RLock()
	p, profiles, status := s.policy, s.profiles, s.catalogStatus()
	s.mu.RUnlock()
	if !status.Available() {
		return p, nil, ErrCatalogUnavailable
	}
	resolved := make([]Resolved, 0, len(p.Bindings))
	for _, b := range p.Bindings {
		binding, err := s.resolve(p, profiles, b)
		if err != nil {
			return p, nil, fmt.Errorf("binding %s/%s: %w", b.Secret, b.Key, err)
		}
		if binding != nil {
			resolved = append(resolved, *binding)
		}
	}
	return p, resolved, nil
}

func (s *Store) resolve(policy Policy, profiles map[string]Profile, binding Binding) (*Resolved, error) {
	base := filepath.Join(s.secretsDir, binding.Secret)
	providerRaw, _ := os.ReadFile(filepath.Join(base, "provider"))
	providers := binding.Providers
	if provider := strings.TrimSpace(string(providerRaw)); provider != "" {
		permitted := false
		for _, candidate := range providers {
			if candidate == provider {
				permitted = true
				break
			}
		}
		if !permitted {
			return nil, errors.New("Secret has no allowed provider type")
		}
		providers = []string{provider}
	}
	resolved := &Resolved{Marker: policy.MarkerPrefix + "." + binding.Secret + "." + binding.Key,
		Secret: binding.Secret, Key: binding.Key}
	seen := map[string]bool{}
	for _, provider := range providers {
		profile := profiles[canonicalType(provider)]
		if profile.DeploymentOwned {
			continue
		}
		for _, host := range profile.Hosts {
			if !seen[host] {
				resolved.Hosts = append(resolved.Hosts, host)
				seen[host] = true
			}
		}
	}
	plainHTTP := false
	urlRaw, _ := os.ReadFile(filepath.Join(base, "url"))
	if custom := strings.TrimSpace(string(urlRaw)); custom != "" {
		endpoint, err := url.Parse(custom)
		if err != nil || endpoint.Hostname() == "" || endpoint.User != nil || endpoint.RawQuery != "" || endpoint.Fragment != "" ||
			(endpoint.Scheme != "https" && endpoint.Scheme != "http") {
			return nil, errors.New("Secret has an invalid url")
		}
		if endpoint.Scheme == "https" {
			host := strings.ToLower(endpoint.Hostname())
			if (endpoint.Port() != "" && endpoint.Port() != "443") || !validDNSHost(host) {
				return nil, errors.New("Secret has an invalid HTTPS host or port")
			}
			resolved.Hosts = append(resolved.Hosts, host)
			resolved.SecretURLHost = host
		} else {
			plainHTTP = true
		}
	}
	if !binding.Refresh {
		value, err := os.ReadFile(filepath.Join(base, binding.Key))
		if err != nil {
			return nil, errors.New("credential key missing or empty")
		}
		resolved.Value = strings.TrimSpace(string(value))
		if plainHTTP && (len(resolved.Hosts) == 0 || resolved.Value == "") {
			return nil, nil
		}
		if resolved.Value == "" {
			return nil, errors.New("credential key missing or empty")
		}
		if len(resolved.Hosts) == 0 {
			return nil, errors.New("no bound hosts")
		}
		return resolved, nil
	}
	if len(resolved.Hosts) == 0 {
		return nil, errors.New("no bound hosts")
	}
	profile := profiles[canonicalType(providers[0])]
	spec, exists := profile.Refresh[binding.Key]
	if !exists || !validRefresh(policy, spec) {
		return nil, errors.New("invalid or disallowed refresh specification")
	}
	if profile.DeploymentOwned {
		issuer, _ := url.Parse(spec.TokenURL)
		if !strings.EqualFold(issuer.Hostname(), resolved.SecretURLHost) {
			return nil, errors.New("refresh issuer is not bound to the credential Secret url")
		}
	}
	if _, err := oauth.ReadMaterial(spec, base); err != nil {
		return nil, errors.New("refresh material unavailable")
	}
	if s.Broker == nil {
		return nil, errors.New("refresh broker unavailable")
	}
	id := binding.Secret + "/" + binding.Key
	resolved.Token = func(ctx context.Context) (string, error) { return s.Broker.Token(ctx, id, spec, base) }
	return resolved, nil
}

func canonicalType(provider string) string {
	if provider == "build" {
		return "nvidia"
	}
	return provider
}

func validKey(key string) bool {
	return keyRE.MatchString(key) && key != "." && key != ".."
}

func validRefresh(policy Policy, spec oauth.Refresh) bool {
	issuer, err := url.Parse(spec.TokenURL)
	if err != nil || issuer.Scheme != "https" || !validDNSHost(issuer.Hostname()) || issuer.User != nil ||
		issuer.RawQuery != "" || issuer.ForceQuery || strings.Contains(spec.TokenURL, "#") ||
		(issuer.Port() != "" && issuer.Port() != "443") || !Allowed(issuer.Hostname(), policy, nil) ||
		spec.Strategy != "oauth2_refresh_token" || spec.RefreshBeforeSeconds < 0 ||
		spec.RefreshBeforeSeconds >= spec.MaxLifetimeSeconds || spec.MaxLifetimeSeconds > 86400 {
		return false
	}
	return validKey(spec.Material.ClientID) && validKey(spec.Material.ClientSecret) && validKey(spec.Material.RefreshToken)
}

func validPattern(host string) bool {
	if strings.Count(host, "*") > 1 || strings.ContainsAny(host, "/:@ ") || net.ParseIP(host) != nil {
		return false
	}
	if strings.Contains(host, "*") {
		parts := strings.Split(host, ".")
		if len(parts) < 3 || !strings.Contains(parts[0], "*") {
			return false
		}
	}
	return host == strings.ToLower(host) && strings.Contains(host, ".")
}

func MatchHost(host, pattern string) bool {
	host, pattern = strings.ToLower(host), strings.ToLower(pattern)
	if host == pattern {
		return true
	}
	if !strings.Contains(pattern, "*") {
		return false
	}
	hostLabels, patternLabels := strings.Split(host, "."), strings.Split(pattern, ".")
	if len(hostLabels) != len(patternLabels) {
		return false
	}
	for index := range hostLabels {
		label, match := hostLabels[index], patternLabels[index]
		if !strings.Contains(match, "*") {
			if label != match {
				return false
			}
			continue
		}
		parts := strings.Split(match, "*")
		if len(parts) != 2 || !strings.HasPrefix(label, parts[0]) ||
			!strings.HasSuffix(label, parts[1]) || len(label) < len(parts[0])+len(parts[1]) {
			return false
		}
	}
	return true
}

func Allowed(host string, p Policy, bindings []Resolved) bool {
	for _, allowed := range p.AllowHosts {
		if MatchHost(host, allowed) {
			return true
		}
	}
	for _, binding := range bindings {
		for _, pattern := range binding.Hosts {
			if MatchHost(host, pattern) {
				return true
			}
		}
	}
	return false
}

func validDNSHost(host string) bool {
	if len(host) > 253 || !strings.Contains(host, ".") || net.ParseIP(host) != nil {
		return false
	}
	for _, label := range strings.Split(host, ".") {
		if len(label) > 63 || !dnsLabelRE.MatchString(label) {
			return false
		}
	}
	return true
}
