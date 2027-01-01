use anyhow::Result;
use async_trait::async_trait;

use super::types::ApiUpdate;

#[async_trait]
pub trait UpdateProcessor: Send + Sync {
    async fn process(&self, update: ApiUpdate) -> Result<()>;
}
