// Persian/Arabic-aware text utilities.

const CHAR_FOLD_MAP: Record<string, string> = {
  "ي": "ی",
  "ك": "ک",
  "ﻻ": "لا",
  "ۀ": "ه",
  "ة": "ه",
  "أ": "ا",
  "إ": "ا",
  "ٱ": "ا",
  "ؤ": "و",
  "ئ": "ی",
  "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
  "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
  "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
  "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
};

const CHAR_FOLD_RE = new RegExp(`[${Object.keys(CHAR_FOLD_MAP).join("")}]`, "g");
const DIACRITICS_RE = /[\u064B-\u065F\u0670\u06D6-\u06ED]/g;
export const ZWNJ = "\u200c";
export const TATWEEL = "\u0640";
const WHITESPACE_RE = /\s+/g;
const PERSIAN_RE = /[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]/g;

const THINKING_BLOCK_PATTERNS = [
  /<think[^>]*>[\s\S]*?<\/think>/gi,
  /<thinking[^>]*>[\s\S]*?<\/thinking>/gi,
  /<reasoning[^>]*>[\s\S]*?<\/reasoning>/gi,
  /<thought[^>]*>[\s\S]*?<\/thought>/gi,
  /<internal_thinking[^>]*>[\s\S]*?<\/internal_thinking>/gi,
  /<chain_of_thought[^>]*>[\s\S]*?<\/chain_of_thought>/gi,
  /<reflection[^>]*>[\s\S]*?<\/reflection>/gi,
  /<analysis[^>]*>[\s\S]*?<\/analysis>/gi,
  /<step_by_step[^>]*>[\s\S]*?<\/step_by_step>/gi,
  /<inner_monologue[^>]*>[\s\S]*?<\/inner_monologue>/gi,
  /<scratchpad[^>]*>[\s\S]*?<\/scratchpad>/gi,
  /<plan[^>]*>[\s\S]*?<\/plan>/gi,
  // Unclosed tags at end of response (truncated generation)
  /<think[^>]*>[^<]*(?:<(?!<\/think>)[^<]*)*$/gi,
  /<thinking[^>]*>[^<]*(?:<(?!<\/thinking>)[^<]*)*$/gi,
  /<reasoning[^>]*>[^<]*(?:<(?!<\/reasoning>)[^<]*)*$/gi,
  /<thought[^>]*>[^<]*(?:<(?!<\/thought>)[^<]*)*$/gi,
  /<internal_thinking[^>]*>[^<]*(?:<(?!<\/internal_thinking>)[^<]*)*$/gi,
  /<chain_of_thought[^>]*>[^<]*(?:<(?!<\/chain_of_thought>)[^<]*)*$/gi,
  /<reflection[^>]*>[^<]*(?:<(?!<\/reflection>)[^<]*)*$/gi,
  /<analysis[^>]*>[^<]*(?:<(?!<\/analysis>)[^<]*)*$/gi,
  /<step_by_step[^>]*>[^<]*(?:<(?!<\/step_by_step>)[^<]*)*$/gi,
  /<inner_monologue[^>]*>[^<]*(?:<(?!<\/inner_monologue>)[^<]*)*$/gi,
  /<scratchpad[^>]*>[^<]*(?:<(?!<\/scratchpad>)[^<]*)*$/gi,
  /<plan[^>]*>[^<]*(?:<(?!<\/plan>)[^<]*)*$/gi,
];

const DETAILS_METADATA_RE = /<details[^>]*>\s*<summary[^>]*>[\s\S]*?<\/summary>\s*<pre[^>]*>[\s\S]*?<\/pre>\s*<\/details>/gi;
const ANY_DETAILS_WITH_REQUEST_ID_RE = /<details[^>]*>(?:(?!<\/details>)[\s\S])*?(?:Response ID|Request ID)(?:(?!<\/details>)[\s\S])*?<\/details>/gi;
const DETAILS_METADATA_ESCAPED_RE = /&lt;details[^&]*&gt;\s*&lt;summary[^&]*&gt;[\s\S]*?&lt;\/summary&gt;\s*&lt;pre[^&]*&gt;[\s\S]*?&lt;\/pre&gt;\s*&lt;\/details&gt;/gi;
const ANY_ESCAPED_DETAILS_WITH_REQUEST_ID_RE = /&lt;details[^&]*&gt;(?:(?!&lt;\/details&gt;)[\s\S])*?(?:Response ID|Request ID)(?:(?!&lt;\/details&gt;)[\s\S])*?&lt;\/details&gt;/gi;

export function escapeRegex(str: string): string {
  return str.replace(/[-[\]{}()*+?.,\\^$|#\s]/g, "\\$&");
}

export function normalizeForMatching(text: string): string {
  if (!text) return "";
  let out = text.normalize("NFKC");
  out = out.replace(CHAR_FOLD_RE, (ch) => CHAR_FOLD_MAP[ch] ?? ch);
  out = out.replace(DIACRITICS_RE, "");
  out = out.replaceAll(ZWNJ, "").replaceAll(TATWEEL, "");
  out = out.toLowerCase();
  out = out.replace(WHITESPACE_RE, " ").trim();
  return out;
}

export function containsTriggerWord(text: string, names: string[]): boolean {
  if (!text || !names.length) return false;
  const normalized = normalizeForMatching(text);
  for (const name of names) {
    const token = normalizeForMatching(name);
    if (!token) continue;
    const pattern = new RegExp(
      `(?<![\\p{L}\\p{N}\\p{M}_${ZWNJ}])${escapeRegex(token)}(?![\\p{L}\\p{N}\\p{M}_${ZWNJ}])`,
      "u"
    );
    if (pattern.test(normalized)) {
      return true;
    }
  }
  return false;
}

export function detectLanguage(text: string): "fa" | "en" {
  if (!text) return "en";
  const persianMatches = text.match(PERSIAN_RE);
  const persian = persianMatches ? persianMatches.length : 0;
  let latin = 0;
  for (const ch of text) {
    if ((ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z")) {
      latin++;
    }
  }
  if (persian === 0 && latin === 0) return "en";
  return persian >= Math.max(latin, 1) ? "fa" : "en";
}

export function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.max(1, Math.floor((text.length + 2) / 3));
}

export function extractDetailsAndThinking(text: string): [string, string | null] {
  if (!text) return [text, null];

  const collectedParts: string[] = [];
  let cleaned = text;

  for (const pattern of THINKING_BLOCK_PATTERNS) {
    const matches = cleaned.match(pattern);
    if (matches) {
      collectedParts.push(...matches);
      cleaned = cleaned.replace(pattern, "");
    }
  }

  for (const pattern of [DETAILS_METADATA_RE, ANY_DETAILS_WITH_REQUEST_ID_RE, DETAILS_METADATA_ESCAPED_RE, ANY_ESCAPED_DETAILS_WITH_REQUEST_ID_RE]) {
    const matches = cleaned.match(pattern);
    if (matches) {
      collectedParts.push(...matches);
      cleaned = cleaned.replace(pattern, "");
    }
  }

  cleaned = cleaned.replace(/\n{3,}/g, "\n\n").trim();
  const extracted = collectedParts.length ? collectedParts.join("\n\n").trim() : null;
  return [cleaned, extracted];
}

export function stripThinkingBlocks(text: string): string {
  if (!text) return text;
  const [cleaned] = extractDetailsAndThinking(text);
  return cleaned;
}

export function formatDisplayName(
  firstName?: string | null,
  lastName?: string | null,
  fallback?: string | null
): string | null {
  const parts: string[] = [];
  if (firstName && firstName.trim()) parts.push(firstName.trim());
  if (lastName && lastName.trim()) parts.push(lastName.trim());
  if (parts.length > 0) return parts.join(" ");
  return fallback ?? null;
}
