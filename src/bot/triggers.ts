import {
  containsTriggerWord,
  escapeRegex,
  normalizeForMatching,
  ZWNJ,
} from "../utils/text";

export interface IdentityConfig {
  nameEn: string;
  nameFa: string;
  triggerNames: string[];
}

export interface TriggersConfig {
  commands: string[];
  mentionNames: boolean;
  replyToBot: boolean;
  privateChatAlways: boolean;
}

export interface TriggerDecision {
  triggered: boolean;
  reason: "mention" | "reply" | "command" | "private" | "";
  cleanedText: string;
}

const STRIP_PUNCT_RE = /^[،,.!?؟:;()[\]{}«»"'@]+|[،,.!?؟:;()[\]{}«»"'@]+$/gu;

export function stripTriggerWord(text: string, names: string[]): string {
  const normalized = normalizeForMatching(text);
  let target: string | null = null;
  for (const name of names) {
    const folded = normalizeForMatching(name);
    if (!folded) continue;
    const pattern = new RegExp(
      `(?<![\\p{L}\\p{N}\\p{M}_${ZWNJ}])${escapeRegex(folded)}(?![\\p{L}\\p{N}\\p{M}_${ZWNJ}])`,
      "u"
    );
    if (pattern.test(normalized)) {
      target = name;
      break;
    }
  }

  if (target === null) {
    return text;
  }

  const tokens = text.split(/\s+/);
  const out: string[] = [];
  let removed = false;
  const targetNorm = normalizeForMatching(target);

  for (const token of tokens) {
    const cleanedToken = token.replace(STRIP_PUNCT_RE, "");
    if (!removed && normalizeForMatching(cleanedToken) === targetNorm) {
      removed = true;
      continue;
    }
    out.push(token);
  }

  return out.join(" ").trim();
}

export class TriggerDetector {
  private names: string[];
  private cfg: TriggersConfig;

  constructor(identity: IdentityConfig, triggersCfg: TriggersConfig) {
    this.names = [...identity.triggerNames];
    this.cfg = triggersCfg;
  }

  addBotUsername(username: string): void {
    const handle = username.replace(/^@/, "");
    if (
      handle &&
      !this.names.some((n) => n.toLowerCase() === handle.toLowerCase())
    ) {
      this.names.push(handle);
    }
  }

  evaluate(params: {
    text: string | null | undefined;
    isReplyToBot: boolean;
    chatType: string;
    command?: string | null;
  }): TriggerDecision {
    const rawText = (params.text || "").trim();

    if (params.command) {
      const commandName = params.command
        .replace(/^\//, "")
        .split("@")[0]
        .toLowerCase();
      if (this.cfg.commands.map((c) => c.toLowerCase()).includes(commandName)) {
        const remainder = rawText.includes(" ")
          ? rawText.substring(rawText.indexOf(" ") + 1).trim()
          : "";
        return { triggered: true, reason: "command", cleanedText: remainder };
      }
      return { triggered: false, reason: "", cleanedText: "" };
    }

    if (!rawText) {
      return { triggered: false, reason: "", cleanedText: "" };
    }

    if (params.chatType === "private" && this.cfg.privateChatAlways) {
      return { triggered: true, reason: "private", cleanedText: rawText };
    }

    if (params.isReplyToBot && this.cfg.replyToBot) {
      return { triggered: true, reason: "reply", cleanedText: rawText };
    }

    if (
      this.cfg.mentionNames &&
      containsTriggerWord(rawText, this.names)
    ) {
      return {
        triggered: true,
        reason: "mention",
        cleanedText: stripTriggerWord(rawText, this.names),
      };
    }

    return { triggered: false, reason: "", cleanedText: "" };
  }
}
