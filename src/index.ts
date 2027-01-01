import { ChatDO } from "./state/chat_do";
import { createRepositories } from "./db";

export { ChatDO };

export interface Env {
  DB: D1Database;
  KV: KVNamespace;
  CHAT_DO: DurableObjectNamespace<ChatDO>;
  VECTORIZE: VectorizeIndex;
  AI: Ai;
  ENVIRONMENT: string;
  BOT_NAME_EN: string;
  BOT_NAME_FA: string;
  LLM_PROVIDER?: string;
  LLM_BASE_URL?: string;
  LLM_MODEL?: string;
  LLM_API_KEY?: string;
  LLM_API_KEYS?: string;
  LLM_PROXY_ENABLED?: string | boolean;
  LLM_PROXY_URL?: string;
  LLM_PROXY_API_KEY?: string;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      try {
        const repos = createRepositories(env.DB);
        const userCount = await repos.users.countAll();

        await env.KV.put("__health_check__", "ok", { expirationTtl: 60 });
        const kvVal = await env.KV.get("__health_check__");

        const chatStub = env.CHAT_DO.get(env.CHAT_DO.idFromName("health-check"));
        const doOk = await chatStub.ping();

        return Response.json({
          status: "ok",
          worker: env.BOT_NAME_EN || "cosmagz-bot",
          checks: {
            database: typeof userCount === "number",
            kv: kvVal === "ok",
            durable_object: doOk === true,
            vectorize: Boolean(env.VECTORIZE),
            ai: Boolean(env.AI),
          },
          timestamp: new Date().toISOString(),
        });
      } catch (err) {
        return Response.json(
          {
            status: "degraded",
            error: err instanceof Error ? err.message : String(err),
            timestamp: new Date().toISOString(),
          },
          { status: 500 }
        );
      }
    }

    if (url.pathname === "/") {
      return new Response(
        JSON.stringify({
          service: env.BOT_NAME_EN || "cosmagz-bot",
          name_fa: env.BOT_NAME_FA || "کسمگز",
          status: "ready",
          stage: 3,
        }),
        {
          headers: { "Content-Type": "application/json; charset=utf-8" },
        }
      );
    }

    return new Response("Not Found", { status: 404 });
  },
};

