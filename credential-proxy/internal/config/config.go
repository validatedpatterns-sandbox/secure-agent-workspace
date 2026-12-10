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
	Hosts   []string
	Refresh map[string]oauth.Refresh
}

type CatalogStatus struct {
	Revision string `json:"catalogRevision"`
	Stale    bool   `json:"catalogStale"`
}

type Resolved struct {
	Token  func(context.Context) (string, error)
	Marker string
	Secret string
	Key    string
	Hosts  []string
	Value  string
}

type Store struct {
	Broker     *oauth.Broker
	path       string
	secretsDir string
	mu         sync.RWMutex
	policy     Policy
	profiles   map[string]Profile
	status     CatalogStatus
}

var ErrCatalogUnavailable = errors.New("credential catalog unavailable")

var nameRE = regexp.MustCompile(`^[a-z0-9][a-z0-9.-]*[a-z0-9]$|^[a-z0-9]$`)
var keyRE = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)
var dnsLabelRE = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]*[a-z0-9])?$`)

func New(path, secretsDir string) (*Store, error) {
	s := &Store{path: path, secretsDir: secretsDir, Broker: &oauth.Broker{}}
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
		if !validDNSHost(h) {
			return fmt.Errorf("invalid allow host %q", h)
		}
	}
	seen := map[string]bool{}
	for _, b := range p.Bindings {
		if !nameRE.MatchString(b.Secret) || !validKey(b.Key) || len(b.Providers) == 0 {
			return errors.New("invalid credential binding")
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
	return s.status
}

func (s *Store) SetCatalog(revision string, profiles map[string]Profile) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.status.Revision != revision {
		s.profiles = profiles
	}
	s.status = CatalogStatus{Revision: revision}
}

func (s *Store) CatalogFailed() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.status.Stale = true
}

func (s *Store) Snapshot() (Policy, []Resolved, error) {
	s.mu.RLock()
	p, profiles, revision := s.policy, s.profiles, s.status.Revision
	s.mu.RUnlock()
	if revision == "" {
		return p, nil, ErrCatalogUnavailable
	}
	resolved := make([]Resolved, 0, len(p.Bindings))
	var failures []error
	for _, b := range p.Bindings {
		binding, err := s.resolve(p, profiles, b)
		if err != nil {
			failures = append(failures, fmt.Errorf("binding %s/%s: %w", b.Secret, b.Key, err))
		} else if binding != nil {
			resolved = append(resolved, *binding)
		}
	}
	return p, resolved, errors.Join(failures...)
}

func (s *Store) resolve(policy Policy, profiles map[string]Profile, binding Binding) (*Resolved, error) {
	base := filepath.Join(s.secretsDir, binding.Secret)
	providerRaw, err := os.ReadFile(filepath.Join(base, "provider"))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, errors.New("provider metadata unavailable")
	}
	providers := make(map[string]bool, len(binding.Providers))
	for _, candidate := range binding.Providers {
		providers[canonicalType(candidate)] = true
	}
	provider := canonicalType(strings.TrimSpace(string(providerRaw)))
	if provider == "" && len(providers) == 1 {
		for candidate := range providers {
			provider = candidate
		}
	}
	if !providers[provider] {
		return nil, errors.New("Secret must select exactly one allowed provider type")
	}
	profile := profiles[provider]
	resolved := &Resolved{Marker: policy.MarkerPrefix + "." + binding.Secret + "." + binding.Key,
		Secret: binding.Secret, Key: binding.Key}
	for _, host := range policy.AllowHosts {
		for _, endpoint := range profile.Hosts {
			if MatchHost(host, endpoint) {
				resolved.Hosts = append(resolved.Hosts, host)
				break
			}
		}
	}
	if !binding.Refresh {
		value, readErr := os.ReadFile(filepath.Join(base, binding.Key))
		resolved.Value = strings.TrimSpace(string(value))
		if resolved.Value == "" || resolved.Value == "unused-key-for-keyless-provider" {
			endpoint, _ := os.ReadFile(filepath.Join(base, "url"))
			if readErr == nil && strings.HasPrefix(strings.TrimSpace(string(endpoint)), "http://") {
				return nil, nil
			}
			return nil, errors.New("credential key missing or empty")
		}
		if len(resolved.Hosts) == 0 {
			return nil, errors.New("no allowed profile hosts")
		}
		return resolved, nil
	}
	if len(resolved.Hosts) == 0 {
		return nil, errors.New("no allowed profile hosts")
	}
	spec, exists := profile.Refresh[binding.Key]
	if !exists || !validRefresh(policy, spec) {
		return nil, errors.New("invalid or disallowed refresh specification")
	}
	if _, err := oauth.ReadMaterial(spec, base); err != nil {
		return nil, errors.New("refresh material unavailable")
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
		(issuer.Port() != "" && issuer.Port() != "443") || !Allowed(issuer.Hostname(), policy) ||
		spec.Strategy != "oauth2_refresh_token" || spec.RefreshBeforeSeconds < 0 ||
		spec.RefreshBeforeSeconds >= spec.MaxLifetimeSeconds || spec.MaxLifetimeSeconds > 86400 {
		return false
	}
	return validKey(spec.Material.ClientID) && validKey(spec.Material.ClientSecret) && validKey(spec.Material.RefreshToken)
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
	if len(patternLabels) < 3 || len(hostLabels) < len(patternLabels) {
		return false
	}
	start := 0
	if patternLabels[0] == "**" {
		hostLabels = hostLabels[len(hostLabels)-len(patternLabels):]
		start = 1
	} else if len(hostLabels) != len(patternLabels) {
		return false
	}
	for index := start; index < len(patternLabels); index++ {
		label, match := hostLabels[index], patternLabels[index]
		if !strings.Contains(match, "*") {
			if label != match {
				return false
			}
			continue
		}
		parts := strings.Split(match, "*")
		if (index > 0 && match != "*") || len(parts) != 2 || !strings.HasPrefix(label, parts[0]) ||
			!strings.HasSuffix(label, parts[1]) || len(label) < len(parts[0])+len(parts[1]) {
			return false
		}
	}
	return true
}

func Allowed(host string, p Policy) bool {
	for _, allowed := range p.AllowHosts {
		if host == allowed {
			return true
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
