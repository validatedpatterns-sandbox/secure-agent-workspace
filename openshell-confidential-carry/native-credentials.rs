// SPDX-License-Identifier: Apache-2.0
//! Registration-scoped CDH resolution for a dedicated confidential supervisor.
//! This is the canonical source. The OpenShell patch imports this module only
//! into the supervisor; the isolated test crate compiles this same file.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::OnceLock;
use std::time::Duration;

use reqwest::{Client, StatusCode, redirect::Policy};
use serde::Deserialize;
use tokio::sync::OnceCell;
use tokio::time::{Instant, sleep, timeout_at};
use zeroize::Zeroizing;

pub const CONFIG_ENV: &str = "SAW_CONFIDENTIAL_BOOTSTRAP_JSON";
const MAX_CONFIG: usize = 64 * 1024;
const MAX_BODY: usize = 64 * 1024;
const MAX_KEY: usize = 16 * 1024;
const STARTUP_LIMIT: Duration = Duration::from_secs(300);
const CDH: &str = "http://127.0.0.1:8006/cdh/resource/";

#[derive(Clone, Copy, Debug, PartialEq, Eq, thiserror::Error)]
pub enum CredentialError {
    #[error("AttestationConfigurationRejected")]
    Configuration,
    #[error("CredentialReleaseDenied")]
    Denied,
    #[error("CredentialFetchUnavailable")]
    Unavailable,
    #[error("CredentialMaterialRejected")]
    Material,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Config {
    schema_version: u8,
    owner: String,
    registration: String,
    #[serde(deserialize_with = "unique_bindings")]
    bindings: BTreeMap<String, Binding>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Bootstrap {
    schema_version: u8,
    policy: serde_json::Value,
    resources: BTreeMap<String, String>,
    #[serde(rename = "publicCAFile")]
    public_ca_file: String,
    native_credentials: Config,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Binding {
    resource: String,
    key: String,
    #[serde(default = "default_value_format")]
    value_format: String,
    endpoints: Vec<Endpoint>,
}

fn default_value_format() -> String {
    "jsonObject".to_string()
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(deny_unknown_fields)]
pub struct Endpoint {
    pub host: String,
    pub port: u32,
    pub path: String,
}

fn unique_bindings<'de, D>(decoder: D) -> Result<BTreeMap<String, Binding>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    struct Unique;
    impl<'de> serde::de::Visitor<'de> for Unique {
        type Value = BTreeMap<String, Binding>;
        fn expecting(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            out.write_str("unique credential bindings")
        }
        fn visit_map<M>(self, mut map: M) -> Result<Self::Value, M::Error>
        where
            M: serde::de::MapAccess<'de>,
        {
            let mut result = BTreeMap::new();
            while let Some((key, value)) = map.next_entry::<String, Binding>()? {
                if result.insert(key, value).is_some() || result.len() > 32 {
                    return Err(serde::de::Error::custom("CredentialBindingRejected"));
                }
            }
            Ok(result)
        }
    }
    decoder.deserialize_map(Unique)
}

fn non_credential_variable(name: &str, value: &str) -> bool {
    !value.starts_with("kbs:")
        && !["API_KEY", "TOKEN", "PASSWORD", "SECRET", "CREDENTIAL"].iter()
            .any(|suffix| name.ends_with(suffix))
}

impl Config {
    fn parse(raw: &str) -> Result<Self, CredentialError> {
        if raw.is_empty() || raw.len() > MAX_CONFIG {
            return Err(CredentialError::Configuration);
        }
        let bootstrap: Bootstrap = match serde_json::from_str(raw) {
            Ok(value) => value,
            Err(_) => return Err(CredentialError::Configuration),
        };
        if !matches!(bootstrap.schema_version, 1 | 2)
            || bootstrap.public_ca_file != "/run/openshell/saw-proxy-ca.pem"
            || !bootstrap.policy.is_object()
            || bootstrap.resources.len() != 1
        {
            return Err(CredentialError::Configuration);
        }
        let config = bootstrap.native_credentials;
        let policy = &bootstrap.policy;
        if policy
            .get("markerPrefix")
            .and_then(serde_json::Value::as_str)
            != Some("saw-cred")
        {
            return Err(CredentialError::Configuration);
        }
        let policy_bindings = policy
            .get("bindings")
            .and_then(serde_json::Value::as_array)
            .ok_or(CredentialError::Configuration)?;
        let profiles = policy
            .get("profiles")
            .and_then(serde_json::Value::as_object)
            .ok_or(CredentialError::Configuration)?;
        let allow_hosts = policy
            .get("allowHosts")
            .and_then(serde_json::Value::as_array)
            .ok_or(CredentialError::Configuration)?;
        let binding = policy_bindings
            .first()
            .ok_or(CredentialError::Configuration)?;
        let secret = binding
            .get("secret")
            .and_then(serde_json::Value::as_str)
            .ok_or(CredentialError::Configuration)?;
        let key = binding
            .get("key")
            .and_then(serde_json::Value::as_str)
            .ok_or(CredentialError::Configuration)?;
        let providers = binding
            .get("providers")
            .and_then(serde_json::Value::as_array)
            .ok_or(CredentialError::Configuration)?;
        let provider = providers.first().and_then(serde_json::Value::as_str)
            .ok_or(CredentialError::Configuration)?;
        // Only static Authorization bearer profiles are supported. Anthropic's
        // x-api-key and OAuth refresh require a separate reviewed contract.
        let environment_key = match provider {
            "nvidia" => "NVIDIA_API_KEY",
            "openai" => "OPENAI_API_KEY",
            "custom-inference" => "CUSTOM_INFERENCE_API_KEY",
            _ => return Err(CredentialError::Configuration),
        };
        let hosts = profiles
            .get(provider)
            .and_then(serde_json::Value::as_array)
            .ok_or(CredentialError::Configuration)?;
        let string_set =
            |items: &[serde_json::Value]| -> Result<BTreeSet<String>, CredentialError> {
                items
                    .iter()
                    .map(|item| {
                        item.as_str()
                            .map(str::to_string)
                            .ok_or(CredentialError::Configuration)
                    })
                    .collect()
            };
        let approved_hosts = string_set(hosts)?;
        let declared_hosts = string_set(allow_hosts)?;
        let endpoints = config
            .bindings
            .get(environment_key)
            .ok_or(CredentialError::Configuration)?;
        let endpoint_hosts: BTreeSet<String> =
            endpoints.endpoints.iter().map(|e| e.host.clone()).collect();
        if policy_bindings.len() != 1
            || profiles.len() != 1
            || binding.as_object().is_none_or(|m| m.len() != 3)
            || secret.is_empty()
            || key != "api_key"
            || providers.len() != 1
            || providers[0].as_str() != Some(provider)
            || config.bindings.len() != 1
            || bootstrap.resources.get(secret) != Some(&endpoints.resource)
            || endpoints.key != key
            || approved_hosts.is_empty()
            || approved_hosts != declared_hosts
            || approved_hosts != endpoint_hosts
            || endpoints.endpoints.iter().any(|e| e.port != 443)
        {
            return Err(CredentialError::Configuration);
        }
        let owner = config.owner.as_bytes();
        if config.schema_version != bootstrap.schema_version
            || owner.is_empty()
            || owner.len() > 20
            || !owner[0].is_ascii_lowercase() && !owner[0].is_ascii_digit()
            || !owner[owner.len() - 1].is_ascii_lowercase()
                && !owner[owner.len() - 1].is_ascii_digit()
            || !owner
                .iter()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-')
            || config.registration.len() != 16
            || !config
                .registration
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || config.bindings.is_empty()
        {
            return Err(CredentialError::Configuration);
        }
        let prefix = format!("default/saw-{}-{}/", config.owner, config.registration);
        for (name, binding) in &config.bindings {
            let old_resource = binding.resource.strip_prefix(&prefix);
            let bridge_resource = binding.resource.strip_prefix("default/saw-cc-")
                .and_then(|value| value.strip_suffix("/value"))
                .is_some_and(|hash| hash.len() == 56
                    && hash.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()));
            let credential = if bootstrap.schema_version == 1 {
                old_resource.ok_or(CredentialError::Configuration)?
            } else {
                if !bridge_resource || binding.value_format != "raw" {
                    return Err(CredentialError::Configuration);
                }
                "inference"
            };
            if name.is_empty()
                || name.len() > 64
                || !name.as_bytes()[0].is_ascii_uppercase() && !name.starts_with('_')
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
                || credential.is_empty()
                || credential.len() > 63
                || matches!(credential, "image-policy" | "browser-proof")
                || !credential
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
                || !credential.as_bytes()[0].is_ascii_alphanumeric()
                || binding.endpoints.is_empty()
                || binding.endpoints.len() > 64
                || binding.endpoints.iter().collect::<BTreeSet<_>>().len()
                    != binding.endpoints.len()
                || binding.endpoints.iter().any(|e| {
                    e.port != 443
                        || e.host.is_empty()
                        || e.host.len() > 253
                        || e.host.split('.').any(|label| {
                            label.is_empty()
                                || label.len() > 63
                                || label.starts_with('-')
                                || label.ends_with('-')
                                || !label.bytes().all(|b| {
                                    b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-'
                                })
                        })
                        || e.host.parse::<std::net::IpAddr>().is_ok()
                        || e.path.len() > 1024
                        || !e.path.is_empty() && !e.path.starts_with('/')
                        || e.path
                            .bytes()
                            .any(|b| b < 0x20 || b == 0x7f || matches!(b, b'?' | b'#' | b'\\'))
                })
                || binding.key.is_empty()
                || binding.key.len() > 64
                || (bootstrap.schema_version == 1 && binding.value_format != "jsonObject")
                || !binding
                    .key
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
            {
                return Err(CredentialError::Configuration);
            }
        }
        Ok(config)
    }
}

/// Native v1 and v2 accept static bearer credentials in Authorization only.
/// These are public declarations, never provider material.
pub struct Placement {
    pub credential_key: String,
    pub environment_keys: Vec<String>,
    pub bearer_authorization_only: bool,
}

// A success is cached until this dedicated supervisor restarts. A startup
// failure is terminal for this process too. A refresh loop cannot reset the
// deadline or silently rotate material outside the controlled restart flow.
struct Resolver {
    config: Config,
    client: Client,
    deadline: Instant,
    material: OnceCell<Result<BTreeMap<String, Zeroizing<String>>, CredentialError>>,
    #[cfg(test)]
    test_cdh: Option<String>,
}

impl Resolver {
    fn new(config: Config) -> Result<Self, CredentialError> {
        crate::initialize_confidential_http();
        let client = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(10))
            .build()
            .map_err(|_| CredentialError::Configuration)?;
        Ok(Self {
            config,
            client,
            deadline: Instant::now() + STARTUP_LIMIT,
            material: OnceCell::new(),
            #[cfg(test)]
            test_cdh: None,
        })
    }

    async fn fetch(&self, url: &str, binding: &Binding) -> Result<Zeroizing<String>, CredentialError> {
        let mut response = self
            .client
            .get(url)
            .send()
            .await
            .map_err(|_| CredentialError::Unavailable)?;
        match response.status() {
            StatusCode::OK => (),
            StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => {
                return Err(CredentialError::Denied);
            }
            status if status.is_redirection() => return Err(CredentialError::Denied),
            _ => return Err(CredentialError::Unavailable),
        }
        if response
            .content_length()
            .is_some_and(|n| n > MAX_BODY as u64)
        {
            return Err(CredentialError::Material);
        }
        let mut body = Zeroizing::new(Vec::new());
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|_| CredentialError::Unavailable)?
        {
            if body.len().saturating_add(chunk.len()) > MAX_BODY {
                return Err(CredentialError::Material);
            }
            body.extend_from_slice(&chunk);
        }
        let value = if binding.value_format == "raw" {
            let bytes = std::mem::take(&mut *body);
            String::from_utf8(bytes).map_err(|_| CredentialError::Material)?
        } else {
            let mut fields: BTreeMap<String, String> =
                serde_json::from_slice(&body).map_err(|_| CredentialError::Material)?;
            fields.remove(&binding.key).ok_or(CredentialError::Material)?
        };
        if value.is_empty() || value.len() > MAX_KEY || value.bytes().any(|b| b < 0x20 || b == 0x7f)
        {
            return Err(CredentialError::Material);
        }
        Ok(Zeroizing::new(value))
    }

    async fn fetch_all(&self) -> Result<BTreeMap<String, Zeroizing<String>>, CredentialError> {
        let mut values = BTreeMap::new();
        for (name, binding) in &self.config.bindings {
            loop {
                let base = CDH;
                #[cfg(test)]
                let base = self.test_cdh.as_deref().unwrap_or(base);
                let attempt = timeout_at(
                    self.deadline,
                    self.fetch(&format!("{base}{}", binding.resource), binding),
                )
                .await;
                match attempt {
                    Ok(Ok(value)) => {
                        values.insert(name.clone(), value);
                        break;
                    }
                    Ok(Err(CredentialError::Unavailable)) => {
                        timeout_at(self.deadline, sleep(Duration::from_secs(1)))
                            .await
                            .map_err(|_| CredentialError::Unavailable)?;
                    }
                    Ok(Err(error)) => return Err(error),
                    Err(_) => return Err(CredentialError::Unavailable),
                }
            }
        }
        Ok(values)
    }

    fn validate_environment(
        &self,
        environment: &HashMap<String, String>,
    ) -> Result<(), CredentialError> {
        if self.config.bindings.iter().any(|(name, binding)| {
            environment.get(name) != Some(&format!("kbs:///{}", binding.resource))
        }) || environment.iter().any(|(name, value)| {
            !non_credential_variable(name, value) && !self.config.bindings.contains_key(name)
        }) {
            return Err(CredentialError::Denied);
        }
        Ok(())
    }

    fn validate_bindings(
        &self,
        non_secret: &[String],
        endpoints: &HashMap<String, Vec<Endpoint>>,
    ) -> Result<(), CredentialError> {
        if self
            .config
            .bindings
            .keys()
            .any(|key| non_secret.contains(key))
            || endpoints.len() != self.config.bindings.len()
            || self.config.bindings.iter().any(|(key, binding)| {
                endpoints.get(key).is_none_or(|actual| {
                    actual.len() != binding.endpoints.len()
                        || actual.iter().collect::<BTreeSet<_>>()
                            != binding.endpoints.iter().collect::<BTreeSet<_>>()
                })
            })
        {
            return Err(CredentialError::Denied);
        }
        Ok(())
    }

    fn validate_placements(
        &self,
        placements: &HashMap<String, Placement>,
    ) -> Result<(), CredentialError> {
        if placements.len() != self.config.bindings.len()
            || self.config.bindings.iter().any(|(name, binding)| {
                placements.get(name).is_none_or(|p| {
                    !p.bearer_authorization_only
                        || p.credential_key != binding.key
                        || p.environment_keys != [name.clone()]
                })
            })
        {
            return Err(CredentialError::Denied);
        }
        Ok(())
    }

    async fn resolve(
        &self,
        environment: &mut HashMap<String, String>,
    ) -> Result<(), CredentialError> {
        self.validate_environment(environment)?;
        let material = self.material.get_or_init(|| self.fetch_all()).await;
        let values = material.as_ref().map_err(|error| *error)?;
        // Commit the whole set only after every resource passes. Partial
        // release can never leak into a provider snapshot.
        for (name, value) in values {
            environment.insert(name.clone(), value.to_string());
        }
        Ok(())
    }
}

static RESOLVER: OnceLock<Result<Option<Resolver>, CredentialError>> = OnceLock::new();

pub fn configured() -> bool {
    std::env::var_os(CONFIG_ENV).is_some()
}

pub async fn resolve_environment(
    environment: &mut HashMap<String, String>,
    non_secret: &[String],
    endpoints: &HashMap<String, Vec<Endpoint>>,
    placements: &HashMap<String, Placement>,
) -> Result<(), CredentialError> {
    let resolver = RESOLVER.get_or_init(|| match std::env::var(CONFIG_ENV) {
        Ok(raw) => Resolver::new(Config::parse(&raw)?).map(Some),
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(_) => Err(CredentialError::Configuration),
    });
    match resolver.as_ref().map_err(|error| *error)? {
        Some(resolver) => {
            resolver.validate_bindings(non_secret, endpoints)?;
            resolver.validate_placements(placements)?;
            resolver.resolve(environment).await
        }
        None if environment.values().any(|value| value.starts_with("kbs:")) => {
            Err(CredentialError::Configuration)
        }
        None => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    fn configuration() -> String {
        r#"{"schemaVersion":1,"policy":{"markerPrefix":"saw-cred","allowHosts":["api.example.test"],"profiles":{"nvidia":["api.example.test"]},"bindings":[{"secret":"inference","key":"api_key","providers":["nvidia"]}]},"resources":{"inference":"default/saw-alice-0123456789abcdef/inference"},"publicCAFile":"/run/openshell/saw-proxy-ca.pem","nativeCredentials":{"schemaVersion":1,"owner":"alice","registration":"0123456789abcdef","bindings":{"NVIDIA_API_KEY":{"resource":"default/saw-alice-0123456789abcdef/inference","key":"api_key","endpoints":[{"host":"api.example.test","port":443,"path":"/v1"}]}}}}"#.into()
    }

    fn environment() -> HashMap<String, String> {
        HashMap::from([(
            "NVIDIA_API_KEY".into(),
            "kbs:///default/saw-alice-0123456789abcdef/inference".into(),
        )])
    }

    #[test]
    fn custom_inference_uses_the_same_endpoint_and_placement_checks() {
        let raw = configuration().replace("nvidia", "custom-inference")
            .replace("NVIDIA_API_KEY", "CUSTOM_INFERENCE_API_KEY");
        assert!(Config::parse(&raw).is_ok());
        assert!(Config::parse(&raw.replace("CUSTOM_INFERENCE_API_KEY", "NVIDIA_API_KEY")).is_err());
        assert!(Config::parse(&raw.replace("custom-inference", "anthropic")).is_err());
    }

    #[test]
    fn rejects_foreign_and_malformed_configuration() {
        let raw = configuration();
        assert!(Config::parse(&raw).is_ok());
        for (from, to) in [
            ("schemaVersion\":1", "schemaVersion\":2"),
            ("markerPrefix\":\"saw-cred\"", "markerPrefix\":\"foreign\""),
            ("saw-alice-", "saw-bob-"),
            ("/inference", "/browser-proof"),
            ("/inference", "/image-policy"),
            ("/inference", "/../inference"),
            ("/inference", "/inference?key=foreign"),
            ("default/", "foreign/"),
            ("/inference", "/inference%2fother"),
            ("NVIDIA_API_KEY", "invalid-key"),
            ("0123456789abcdef", "0123456789abcdeg"),
            (
                "\"key\":\"api_key\"",
                "\"key\":\"api_key\",\"extra\":\"denied\"",
            ),
        ] {
            assert_eq!(
                Config::parse(&raw.replace(from, to)).err(),
                Some(CredentialError::Configuration)
            );
        }
        assert!(
            Config::parse(&raw.replace(
                "\"owner\":\"alice\"",
                "\"owner\":\"alice\",\"owner\":\"bob\""
            ))
            .is_err()
        );
        assert!(
            Config::parse(
                &raw.replace("{\"schemaVersion\"", "{\"unknown\":true,\"schemaVersion\"")
            )
            .is_err()
        );
        assert!(Config::parse(&(raw + " trailing")).is_err());
    }

    #[tokio::test]
    async fn measured_endpoints_cannot_be_bypassed_or_marked_public() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        let endpoints = HashMap::from([(
            "NVIDIA_API_KEY".into(),
            vec![Endpoint {
                host: "api.example.test".into(),
                port: 443,
                path: "/v1".into(),
            }],
        )]);
        assert_eq!(resolver.validate_bindings(&[], &endpoints), Ok(()));
        assert_eq!(
            resolver.validate_bindings(&["NVIDIA_API_KEY".into()], &endpoints),
            Err(CredentialError::Denied)
        );
        assert_eq!(
            resolver.validate_bindings(&[], &HashMap::new()),
            Err(CredentialError::Denied)
        );
        for change in ["host", "port", "path", "duplicate"] {
            let mut bad = endpoints.clone();
            let value = bad.get_mut("NVIDIA_API_KEY").unwrap();
            match change {
                "host" => value[0].host = "foreign.example.test".into(),
                "port" => value[0].port = 80,
                "path" => value[0].path = "/unapproved".into(),
                _ => value.push(value[0].clone()),
            }
            assert_eq!(
                resolver.validate_bindings(&[], &bad),
                Err(CredentialError::Denied)
            );
        }
    }

    #[tokio::test]
    async fn rejects_changed_or_missing_native_header_placement() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        assert_eq!(
            resolver.validate_placements(&HashMap::new()),
            Err(CredentialError::Denied)
        );
        for changed in [false, true] {
            let placements = HashMap::from([(
                "NVIDIA_API_KEY".into(),
                Placement {
                    credential_key: "api_key".into(),
                    environment_keys: vec!["NVIDIA_API_KEY".into()],
                    bearer_authorization_only: !changed,
                },
            )]);
            assert_eq!(
                resolver.validate_placements(&placements),
                if changed {
                    Err(CredentialError::Denied)
                } else {
                    Ok(())
                }
            );
        }
        let placements = HashMap::from([(
            "NVIDIA_API_KEY".into(),
            Placement {
                credential_key: "foreign".into(),
                environment_keys: vec!["PUBLIC_VALUE".into()],
                bearer_authorization_only: true,
            },
        )]);
        assert_eq!(
            resolver.validate_placements(&placements),
            Err(CredentialError::Denied)
        );
    }

    #[tokio::test]
    async fn rejects_plaintext_or_foreign_reference_before_fetch() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        for value in [
            "literal-test-key",
            "kbs:///default/saw-bob-0123456789abcdef/inference",
            "saw-cred:legacy",
        ] {
            let env = HashMap::from([("NVIDIA_API_KEY".into(), value.into())]);
            assert_eq!(
                resolver.validate_environment(&env),
                Err(CredentialError::Denied)
            );
        }
        let mut env = environment();
        env.insert(
            "FOREIGN_API_KEY".into(),
            "kbs:///default/saw-bob-0123456789abcdef/inference".into(),
        );
        assert_eq!(
            resolver.validate_environment(&env),
            Err(CredentialError::Denied)
        );
    }

    async fn server(response: Vec<u8>) -> (String, tokio::task::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let task = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = vec![0; 4096];
            let count = stream.read(&mut request).await.unwrap();
            stream.write_all(&response).await.unwrap();
            String::from_utf8(request[..count].to_vec()).unwrap()
        });
        (
            format!("http://{address}/cdh/resource/default/saw-alice-0123456789abcdef/inference"),
            task,
        )
    }

    #[tokio::test]
    async fn fetches_json_and_does_not_send_a_provider_credential() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        let binding = resolver.config.bindings.get("NVIDIA_API_KEY").unwrap();
        let body = r#"{"api_key":"synthetic-test-value"}"#;
        let (url, request) = server(
            format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            )
            .into_bytes(),
        )
        .await;
        assert_eq!(
            resolver.fetch(&url, binding).await.unwrap().as_str(),
            "synthetic-test-value"
        );
        let request = request.await.unwrap();
        assert!(!request.contains("Authorization:"));
        assert!(!request.contains("synthetic-test-value"));
    }

    #[tokio::test]
    async fn safe_denial_never_includes_response_body() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        let binding = resolver.config.bindings.get("NVIDIA_API_KEY").unwrap();
        for status in [401, 403, 302, 500] {
            let body = "SYNTHETIC-BODY-MUST-NOT-APPEAR";
            let (url,request)=server(format!("HTTP/1.1 {status} Test\r\nLocation: http://127.0.0.1:1/foreign\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",body.len(),body).into_bytes()).await;
            let error = resolver.fetch(&url, binding).await.unwrap_err();
            assert_eq!(
                error,
                if status == 500 {
                    CredentialError::Unavailable
                } else {
                    CredentialError::Denied
                }
            );
            assert!(!error.to_string().contains(body));
            request.await.unwrap();
        }
    }

    #[tokio::test]
    async fn bounds_and_validates_material() {
        let resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        let binding = resolver.config.bindings.get("NVIDIA_API_KEY").unwrap();
        for body in [
            "not-json".to_string(),
            "{}".into(),
            r#"{"api_key":""}"#.into(),
            r#"{"api_key":"line\nbreak"}"#.into(),
            format!("{{\"api_key\":\"{}\"}}", "x".repeat(MAX_KEY + 1)),
            "x".repeat(MAX_BODY + 1),
        ] {
            let (url, request) = server(
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                )
                .into_bytes(),
            )
            .await;
            assert_eq!(
                resolver.fetch(&url, binding).await.err(),
                Some(CredentialError::Material)
            );
            request.await.unwrap();
        }
    }

    fn bridge_configuration() -> String {
        let mut value: serde_json::Value = serde_json::from_str(&configuration()).unwrap();
        let uri = format!("default/saw-cc-{}{}", "a".repeat(56), "/value");
        value["schemaVersion"] = serde_json::json!(2);
        value["resources"]["inference"] = serde_json::json!(uri);
        value["nativeCredentials"]["schemaVersion"] = serde_json::json!(2);
        value["nativeCredentials"]["bindings"]["NVIDIA_API_KEY"]["resource"] =
            value["resources"]["inference"].clone();
        value["nativeCredentials"]["bindings"]["NVIDIA_API_KEY"]["valueFormat"] =
            serde_json::json!("raw");
        serde_json::to_string(&value).unwrap()
    }

    #[tokio::test]
    async fn raw_bridge_value_rejects_empty_control_and_oversized_material() {
        let resolver = Resolver::new(Config::parse(&bridge_configuration()).unwrap()).unwrap();
        let binding = resolver.config.bindings.get("NVIDIA_API_KEY").unwrap();
        for body in [
            String::new(),
            "line\nbreak".to_string(),
            "x".repeat(MAX_KEY + 1),
            "x".repeat(MAX_BODY + 1),
        ] {
            let (url, request) = server(
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(), body
                )
                .into_bytes(),
            )
            .await;
            assert_eq!(
                resolver.fetch(&url, binding).await.err(),
                Some(CredentialError::Material)
            );
            request.await.unwrap();
        }
    }

    #[tokio::test]
    async fn fetches_raw_trustee_bridge_value() {
        let resolver = Resolver::new(Config::parse(&bridge_configuration()).unwrap()).unwrap();
        let binding = resolver.config.bindings.get("NVIDIA_API_KEY").unwrap();
        let body = "synthetic-bridge-value";
        let (url, request) = server(
            format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(), body
            )
            .into_bytes(),
        )
        .await;
        assert_eq!(resolver.fetch(&url, binding).await.unwrap().as_str(), body);
        let request = request.await.unwrap();
        assert!(!request.contains("Authorization:"));
        assert!(!request.contains(body));
    }

    #[tokio::test]
    async fn denied_resource_preserves_placeholder_and_caches_failure() {
        let mut resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        resolver.test_cdh = Some(format!(
            "http://{}/cdh/resource/",
            listener.local_addr().unwrap()
        ));
        let requests = tokio::spawn(async move {
            let body = "synthetic-denial-body";
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut request = [0; 4096];
            socket.read(&mut request).await.unwrap();
            let response = format!(
                "HTTP/1.1 403 Test\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            socket.write_all(response.as_bytes()).await.unwrap();
        });
        let mut env = environment();
        let before = env.clone();
        assert_eq!(
            resolver.resolve(&mut env).await,
            Err(CredentialError::Denied)
        );
        assert_eq!(env, before);
        requests.await.unwrap();
        // The listener is gone. A retry must return the cached denial without
        // attempting another request or exposing the first released value.
        assert_eq!(
            resolver.resolve(&mut env).await,
            Err(CredentialError::Denied)
        );
        assert_eq!(env, before);
    }

    #[tokio::test]
    async fn transient_unavailability_retries_within_the_original_deadline() {
        let mut resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        resolver.deadline = Instant::now() + Duration::from_secs(5);
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        resolver.test_cdh = Some(format!(
            "http://{}/cdh/resource/",
            listener.local_addr().unwrap()
        ));
        let requests = tokio::spawn(async move {
            for (status, body) in [
                (503, "not-ready"),
                (200, r#"{"api_key":"synthetic-after-retry"}"#),
            ] {
                let (mut socket, _) = listener.accept().await.unwrap();
                let mut request = [0; 4096];
                socket.read(&mut request).await.unwrap();
                let response = format!(
                    "HTTP/1.1 {status} Test\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                socket.write_all(response.as_bytes()).await.unwrap();
            }
        });
        let mut env = environment();
        resolver.resolve(&mut env).await.unwrap();
        assert_eq!(env["NVIDIA_API_KEY"], "synthetic-after-retry");
        requests.await.unwrap();
    }

    #[tokio::test]
    async fn cached_release_survives_deadline_but_rejects_rebinding() {
        let mut resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        resolver.deadline = Instant::now() - Duration::from_secs(1);
        resolver
            .material
            .set(Ok(BTreeMap::from([(
                "NVIDIA_API_KEY".into(),
                Zeroizing::new("synthetic-test-value".into()),
            )])))
            .unwrap();
        let mut env = environment();
        resolver.resolve(&mut env).await.unwrap();
        assert_eq!(env["NVIDIA_API_KEY"], "synthetic-test-value");
        let mut changed = environment();
        changed.insert(
            "NVIDIA_API_KEY".into(),
            "kbs:///default/saw-bob-0123456789abcdef/inference".into(),
        );
        assert_eq!(
            resolver.resolve(&mut changed).await,
            Err(CredentialError::Denied)
        );
    }

    #[tokio::test]
    async fn failed_startup_is_bounded_and_cached_without_partial_changes() {
        let mut resolver = Resolver::new(Config::parse(&configuration()).unwrap()).unwrap();
        resolver.deadline = Instant::now() - Duration::from_secs(1);
        let mut env = environment();
        let before = env.clone();
        assert_eq!(
            resolver.resolve(&mut env).await,
            Err(CredentialError::Unavailable)
        );
        assert_eq!(env, before);
        assert_eq!(
            resolver.resolve(&mut env).await,
            Err(CredentialError::Unavailable)
        );
        assert_eq!(env, before);
    }
}
