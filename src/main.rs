//! Cosmags binary entrypoint. Thin by design — all logic lives in the
//! [`cosmags`] library crate so it is unit- and integration-testable.

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    cosmags::run().await
}
