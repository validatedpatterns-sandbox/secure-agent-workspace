package kube

import (
	"context"
	"encoding/json"
	"encoding/pem"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/ca"
)

func TestInitCAIsIdempotent(t *testing.T) {
	var secret, configMap object
	secretPosts, configPosts := 0, 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v1/namespaces/saw-test/secrets/saw-credential-proxy-ca":
			if secret.Metadata.Name == "" {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			_ = json.NewEncoder(w).Encode(secret)
		case "/api/v1/namespaces/saw-test/secrets":
			secretPosts++
			_ = json.NewDecoder(r.Body).Decode(&secret)
			_ = json.NewEncoder(w).Encode(secret)
		case "/api/v1/namespaces/saw-test/configmaps/saw-proxy-ca":
			if configMap.Metadata.Name == "" {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			_ = json.NewEncoder(w).Encode(configMap)
		case "/api/v1/namespaces/saw-test/configmaps":
			configPosts++
			_ = json.NewDecoder(r.Body).Decode(&configMap)
			_ = json.NewEncoder(w).Encode(configMap)
		default:
			t.Errorf("unexpected API request: %s %s", r.Method, r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	token := filepath.Join(t.TempDir(), "token")
	writeFile(t, token, []byte("test-token"))
	c := &client{base: server.URL, tokenPath: token, http: server.Client()}
	for range 2 {
		if err := initCA(c, "saw-test", "saw-credential-proxy-ca", "saw-proxy-ca"); err != nil {
			t.Fatal(err)
		}
	}
	if secretPosts != 1 || configPosts != 1 || secret.Data["tls.key"] == "" || configMap.Data["ca.crt"] == "" {
		t.Fatalf("CA recreated or incomplete: secret POSTs=%d, ConfigMap POSTs=%d", secretPosts, configPosts)
	}
}

func writeFile(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
}

func TestCatalogRequestIdentityAndRotation(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.RequestURI() != "/api/v1/namespaces/governance/configmaps/"+catalogName {
			t.Errorf("unexpected catalog request: %s %s", r.Method, r.URL.RequestURI())
			w.WriteHeader(http.StatusNotFound)
			return
		}
		result := object{Kind: "ConfigMap", APIVersion: "v1", Metadata: metadata{
			Namespace: "governance", Name: catalogName, ResourceVersion: "1",
			Annotations: map[string]string{shippedProfilesAnnotation: `["gmail"]`},
		}, Data: map[string]string{"gmail.yaml": "id: gmail"}}
		switch r.Header.Get("Authorization") {
		case "Bearer initial":
		case "Bearer rotated":
			result.Metadata.ResourceVersion = "2"
		case "Bearer wrong-namespace":
			result.Metadata.Namespace = "elsewhere"
		case "Bearer wrong-name":
			result.Metadata.Name = "elsewhere"
		case "Bearer wrong-kind":
			result.Kind = "Secret"
		case "Bearer missing-revision":
			result.Metadata.ResourceVersion = ""
		case "Bearer redirect":
			http.Redirect(w, r, "/unexpected", http.StatusTemporaryRedirect)
			return
		default:
			w.WriteHeader(http.StatusForbidden)
			return
		}
		_ = json.NewEncoder(w).Encode(result)
	}))
	defer server.Close()
	serviceAccount := t.TempDir()
	caPath := filepath.Join(serviceAccount, "ca.crt")
	writeFile(t, caPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw}))
	host, port, err := net.SplitHostPort(server.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("KUBERNETES_SERVICE_HOST", host)
	t.Setenv("KUBERNETES_SERVICE_PORT", port)
	reader, err := NewCatalogReader("governance", serviceAccount)
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct{ token, revision string }{
		{"initial", "1"}, {"rotated", "2"}, {"wrong-namespace", ""}, {"wrong-name", ""}, {"wrong-kind", ""},
		{"missing-revision", ""}, {"forbidden", ""}, {"redirect", ""},
	} {
		writeFile(t, filepath.Join(serviceAccount, "token"), []byte(test.token+"\n"))
		snapshot, err := reader(context.Background())
		if test.revision == "" {
			if err == nil || snapshot.Revision != "" || snapshot.Data != nil {
				t.Fatalf("invalid response accepted for %s", test.token)
			}
		} else if err != nil || snapshot.Revision != test.revision || snapshot.Data["gmail.yaml"] != "id: gmail" ||
			snapshot.Shipped != `["gmail"]` {
			t.Fatalf("valid response refused for %s: %s %v", test.token, snapshot.Revision, err)
		}
	}
	otherCA, _, err := ca.Generate()
	if err != nil {
		t.Fatal(err)
	}
	writeFile(t, caPath, otherCA)
	reader, err = NewCatalogReader("governance", serviceAccount)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := reader(context.Background()); err == nil {
		t.Fatal("untrusted API certificate accepted")
	}
}
