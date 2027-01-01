/**
 * Vector storage abstraction for semantic memory embeddings.
 * Wraps Cloudflare Vectorize binding with fallback for environments without Vectorize.
 */

export interface VectorMatch {
  id: string;
  score: number;
  metadata?: Record<string, unknown>;
}

export interface VectorStore {
  upsert(
    vectors: Array<{
      id: string;
      values: number[];
      metadata?: Record<string, unknown>;
    }>
  ): Promise<void>;
  query(
    vector: number[],
    topK: number,
    filter?: Record<string, unknown>
  ): Promise<VectorMatch[]>;
  deleteByIds(ids: string[]): Promise<void>;
}

export class CloudflareVectorStore implements VectorStore {
  constructor(private readonly index: VectorizeIndex) {}

  async upsert(
    vectors: Array<{
      id: string;
      values: number[];
      metadata?: Record<string, unknown>;
    }>
  ): Promise<void> {
    const formatted: VectorizeVector[] = vectors.map((v) => ({
      id: v.id,
      values: v.values,
      metadata: v.metadata as Record<string, VectorizeVectorMetadata> | undefined,
    }));
    await this.index.upsert(formatted);
  }

  async query(
    vector: number[],
    topK: number,
    filter?: Record<string, unknown>
  ): Promise<VectorMatch[]> {
    const matches = await this.index.query(vector, {
      topK,
      filter: filter as VectorizeVectorMetadataFilter,
      returnMetadata: "all",
    });

    return (matches.matches || []).map((m) => ({
      id: m.id,
      score: m.score,
      metadata: (m.metadata as Record<string, unknown>) || undefined,
    }));
  }

  async deleteByIds(ids: string[]): Promise<void> {
    if (!ids.length) return;
    await this.index.deleteByIds(ids);
  }
}
