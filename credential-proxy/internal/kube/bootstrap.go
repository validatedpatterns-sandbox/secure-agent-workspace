package kube

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/ca"
)

type client struct {
	base, tokenPath string
	http            *http.Client
}

type object struct {
	APIVersion string            `json:"apiVersion,omitempty"`
	Kind       string            `json:"kind,omitempty"`
	Metadata   metadata          `json:"metadata"`
	Type       string            `json:"type,omitempty"`
	Data       map[string]string `json:"data,omitempty"`
}

type metadata struct {
	Name            string            `json:"name"`
	Namespace       string            `json:"namespace,omitempty"`
	ResourceVersion string            `json:"resourceVersion,omitempty"`
	Annotations     map[string]string `json:"annotations,omitempty"`
}

const ServiceAccountDir = "/var/run/secrets/kubernetes.io/serviceaccount"
const catalogName = "governance-interceptor-profiles"
const shippedProfilesAnnotation = "saw.redhat.com/shipped-provider-profiles"

type CatalogSnapshot struct {
	Revision string
	Data     map[string]string
	Shipped  string
}

var namespacePattern = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`)

func newClient(sa string) (*client, error) {
	caPEM, err := os.ReadFile(filepath.Join(sa, "ca.crt"))
	if err != nil {
		return nil, err
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(caPEM) {
		return nil, errors.New("invalid Kubernetes API CA")
	}
	host := os.Getenv("KUBERNETES_SERVICE_HOST")
	port := os.Getenv("KUBERNETES_SERVICE_PORT")
	if host == "" || port == "" {
		return nil, errors.New("Kubernetes API service is not configured")
	}
	return &client{
		base:      "https://" + net.JoinHostPort(host, port),
		tokenPath: filepath.Join(sa, "token"),
		http: &http.Client{
			Timeout:       15 * time.Second,
			Transport:     &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}},
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
	}, nil
}

func (c *client) call(method, path string, body *object) (int, object, error) {
	return c.callContext(context.Background(), method, path, body)
}

func (c *client) callContext(ctx context.Context, method, path string, body *object) (int, object, error) {
	var payload io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return 0, object{}, err
		}
		payload = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+path, payload)
	if err != nil {
		return 0, object{}, err
	}
	token, err := os.ReadFile(c.tokenPath)
	if err != nil {
		return 0, object{}, err
	}
	identity := strings.TrimSpace(string(token))
	if identity == "" || strings.ContainsAny(identity, "\r\n") {
		return 0, object{}, errors.New("invalid Kubernetes ServiceAccount token")
	}
	req.Header.Set("Authorization", "Bearer "+identity)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return 0, object{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return resp.StatusCode, object{}, nil
	}
	var result object
	if err := json.NewDecoder(io.LimitReader(resp.Body, 2<<20)).Decode(&result); err != nil {
		return 0, object{}, err
	}
	return resp.StatusCode, result, nil
}

func NewCatalogReader(namespace, sa string) (func(context.Context) (CatalogSnapshot, error), error) {
	if !namespacePattern.MatchString(namespace) {
		return nil, errors.New("SAW_GOVERNANCE_NAMESPACE must name a Kubernetes namespace")
	}
	c, err := newClient(sa)
	if err != nil {
		return nil, err
	}
	path := "/api/v1/namespaces/" + namespace + "/configmaps/" + catalogName
	return func(ctx context.Context) (CatalogSnapshot, error) {
		status, result, err := c.callContext(ctx, http.MethodGet, path, nil)
		if err != nil {
			return CatalogSnapshot{}, err
		}
		if status != http.StatusOK {
			return CatalogSnapshot{}, fmt.Errorf("read governance catalog: HTTP %d", status)
		}
		if result.Kind != "ConfigMap" || result.APIVersion != "v1" || result.Metadata.Namespace != namespace ||
			result.Metadata.Name != catalogName || strings.TrimSpace(result.Metadata.ResourceVersion) == "" {
			return CatalogSnapshot{}, errors.New("unexpected governance catalog identity or revision")
		}
		return CatalogSnapshot{Revision: result.Metadata.ResourceVersion, Data: result.Data,
			Shipped: result.Metadata.Annotations[shippedProfilesAnnotation]}, nil
	}, nil
}

// InitCA creates the private CA exactly once. A second hook run only repairs
// the public ConfigMap; it never replaces an existing signing key.
func InitCA(namespace, secretName, mapName string) error {
	if namespace == "" || secretName == "" || mapName == "" {
		return errors.New("namespace and CA object names are required")
	}
	c, err := newClient(ServiceAccountDir)
	if err != nil {
		return err
	}
	return initCA(c, namespace, secretName, mapName)
}

func initCA(c *client, namespace, secretName, mapName string) error {
	base := "/api/v1/namespaces/" + namespace
	secretPath := base + "/secrets/" + secretName
	status, secret, err := c.call(http.MethodGet, secretPath, nil)
	if err != nil {
		return err
	}
	if status == http.StatusNotFound {
		cert, key, err := ca.Generate()
		if err != nil {
			return err
		}
		created := object{APIVersion: "v1", Kind: "Secret", Metadata: metadata{Name: secretName}, Type: "Opaque",
			Data: map[string]string{"tls.crt": base64.StdEncoding.EncodeToString(cert),
				"tls.key": base64.StdEncoding.EncodeToString(key)}}
		status, secret, err = c.call(http.MethodPost, base+"/secrets", &created)
		if err != nil {
			return err
		}
		if status == http.StatusConflict {
			status, secret, err = c.call(http.MethodGet, secretPath, nil)
			if err != nil {
				return err
			}
		}
	}
	if status < 200 || status >= 300 {
		return fmt.Errorf("read or create proxy CA Secret: HTTP %d", status)
	}
	certPEM, err := base64.StdEncoding.DecodeString(secret.Data["tls.crt"])
	if err != nil {
		return errors.New("proxy CA Secret has invalid certificate data")
	}
	keyPEM, err := base64.StdEncoding.DecodeString(secret.Data["tls.key"])
	if err != nil {
		return errors.New("proxy CA Secret has invalid key data")
	}
	if _, err := tls.X509KeyPair(certPEM, keyPEM); err != nil {
		return errors.New("proxy CA Secret has an invalid certificate/key pair")
	}
	mapPath := base + "/configmaps/" + mapName
	status, existing, err := c.call(http.MethodGet, mapPath, nil)
	if err != nil {
		return err
	}
	if status == http.StatusOK && existing.Data["ca.crt"] == string(certPEM) {
		return nil
	}
	configMap := object{APIVersion: "v1", Kind: "ConfigMap", Metadata: metadata{Name: mapName},
		Data: map[string]string{"ca.crt": string(certPEM)}}
	method, path := http.MethodPost, base+"/configmaps"
	if status == http.StatusOK {
		method, path = http.MethodPut, mapPath
		configMap.Metadata.ResourceVersion = existing.Metadata.ResourceVersion
	} else if status != http.StatusNotFound {
		return fmt.Errorf("read proxy CA ConfigMap: HTTP %d", status)
	}
	status, _, err = c.call(method, path, &configMap)
	if err != nil {
		return err
	}
	if status < 200 || status >= 300 {
		return fmt.Errorf("write proxy CA ConfigMap: HTTP %d", status)
	}
	return nil
}
