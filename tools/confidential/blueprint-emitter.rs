// Test-only module for the pinned OpenShell c2775b8 Kubernetes driver after
// applying SAW's canonical kubernetes-driver.patch. See the AMD runbook.
// Never include this instrumentation in a published gateway image.
use super::*;

const REVIEWED_OPENSHELL_COMMIT: &str = "c2775b8df05619cdd57cb354ea8cd829ec79ee40";

#[test]
#[ignore]
fn emit() {
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"]).output().expect("pinned source checkout");
    assert!(revision.status.success());
    assert_eq!(String::from_utf8(revision.stdout).unwrap().trim(), REVIEWED_OPENSHELL_COMMIT,
        "review the driver overrides and Pod constructor before changing the OpenShell source");
    let input = std::env::var("SAW_BLUEPRINT_INPUT").expect("public input path");
    let output = std::env::var("SAW_BLUEPRINT_OUTPUT").expect("new output path");
    let x: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(input).unwrap()).unwrap();
    let c: crate::config::KubernetesComputeConfig = serde_json::from_value(x["driver"].clone()).unwrap();
    c.validate_configuration().unwrap();
    // This recipe covers the public-image SAW installation. A proxy/SPIFFE
    // deployment needs its own explicit constructor arguments and review.
    assert!(c.https_proxy.is_none() && c.no_proxy.is_none());
    assert!(c.proxy_auth_secret_name.is_none() && !c.provider_spiffe_enabled());
    let namespace = x["namespace"].as_str().unwrap();
    let cr_name = x["crName"].as_str().unwrap_or("default--notebook");
    let id = "01234567-89ab-4cde-8fab-0123456789ab";
    let names = SandboxRuntimeNames::for_generation(id, "0123456789abcdef");
    let main = openshell_core::sandbox_env::MainProcessConfig {
        version: 1,
        command: serde_json::from_value(x["command"].clone()).unwrap(),
        tty: x["tty"].as_bool().unwrap(),
        await_main_process_attachment: false,
    };
    let owner = sandbox_owner_reference(cr_name, "22222222-2222-4222-8222-222222222222", "agents.x-k8s.io/v1beta1", false);
    let tracing = vec![(openshell_core::sandbox_env::GATEWAY_NAME, c.gateway_id.clone())];
    let mut pod = with_runtime_class(
        crate::app_listener::configure_supervisor_pod(
            supervisor_pod(
                namespace, &names, id, x["sandboxName"].as_str().unwrap(),
                &c.gateway_id, &c.supervisor_image, c.supervisor_image_pull_policy,
                &c.service_account_name, x["uid"].as_u64().unwrap().try_into().unwrap(),
                x["gid"].as_u64().unwrap().try_into().unwrap(), &[], &c.grpc_endpoint,
                c.supervisor_client_tls(), &serde_json::to_string(&main).unwrap(),
                "info", c.effective_sa_token_ttl_secs(), None, None, None,
                false, false, false, &c.ipv6_egress_config().supervisor_args(),
                None, None, owner, &tracing, c.sandbox_attach_request_timeout_seconds,
            ).unwrap(),
            &c.sandbox_runtime.app_listener,
        ),
        &c.supervisor_runtime_class_name,
    );
    let approval = c.confidential_supervisors.get(&format!("{namespace}/{cr_name}")).unwrap();
    pod.spec.as_mut().unwrap().containers[0].env.as_mut().unwrap().push(k8s_openapi::api::core::v1::EnvVar {
        name: "SAW_CONFIDENTIAL_BOOTSTRAP_JSON".into(), value: Some(approval.bootstrap_json.clone()), value_from: None,
    });
    pod.metadata.annotations.as_mut().unwrap().insert("io.katacontainers.config.hypervisor.cc_init_data".into(), approval.init_data.clone());
    configure_confidential_memory(&mut pod).unwrap();
    use std::io::Write;
    let mut file = std::fs::OpenOptions::new().write(true).create_new(true).open(output).unwrap();
    file.write_all(serde_json::to_string_pretty(&pod).unwrap().as_bytes()).unwrap();
}
