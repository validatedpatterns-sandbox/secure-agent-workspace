// The isolated client has TLS disabled: CDH is fixed to guest loopback HTTP.
// The full supervisor test suite verifies OpenShell's crypto initialization.
fn initialize_confidential_http() {}
#[path = "../native-credentials.rs"]
mod confidential_credentials;
pub use confidential_credentials::*;
