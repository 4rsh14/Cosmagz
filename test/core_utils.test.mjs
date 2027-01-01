import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, "..");

const compiledCorePath = "/tmp/opencode/compiled_core.mjs";
await esbuild.build({
  entryPoints: [path.join(projectRoot, "src", "core.ts")],
  bundle: true,
  format: "esm",
  outfile: compiledCorePath,
  target: "es2022",
  external: ["cloudflare:workers"],
});

const {
  normalizeForMatching,
  containsTriggerWord,
  detectLanguage,
  estimateTokens,
  formatDisplayName,
  stripThinkingBlocks,
  extractDetailsAndThinking,
  TriggerDetector,
  splitMessage,
  PromptBuilder,
} = await import(`file://${compiledCorePath}?t=${Date.now()}`);

test("Core Utilities: Text Normalization & Persian Handling", async (t) => {
  await t.test("normalize folds Arabic characters, diacritics and digits", () => {
    const raw = "يَكْتُبُ ١٢٣ کسم‌گز";
    const norm = normalizeForMatching(raw);
    assert.ok(norm.includes("ی"));
    assert.ok(norm.includes("123"));
    assert.ok(norm.includes("کسمگز"));
  });

  await t.test("containsTriggerWord matches start and mid-sentence", () => {
    const names = ["cosmagz", "کسمگز"];
    assert.equal(containsTriggerWord("کسمگز چطوری؟", names), true);
    assert.equal(containsTriggerWord("کسم‌گز چطوری", names), true);
    assert.equal(containsTriggerWord("cosmagz how are you", names), true);
    assert.equal(containsTriggerWord("سلام کسمگز، چطوری؟", names), true);
    assert.equal(containsTriggerWord("Hey cosmagz tell me a joke", names), true);
  });

  await t.test("containsTriggerWord avoids false substring match", () => {
    const names = ["کسمگز"];
    assert.equal(containsTriggerWord("یک کسمگزی دیگر", names), false);
  });

  await t.test("detectLanguage distinguishes Persian vs English", () => {
    assert.equal(detectLanguage("سلام، حال شما چطوره؟"), "fa");
    assert.equal(detectLanguage("Hello, how are you today?"), "en");
    assert.equal(detectLanguage("12345 !!!"), "en");
  });

  await t.test("estimateTokens", () => {
    assert.equal(estimateTokens(""), 0);
    assert.ok(estimateTokens("hello") >= 1);
    assert.ok(estimateTokens("یک متن فارسی نسبتاً طولانی برای تست توکن‌ها") > 5);
  });

  await t.test("formatDisplayName formats names correctly", () => {
    assert.equal(formatDisplayName("John", "Doe"), "John Doe");
    assert.equal(formatDisplayName("John", null), "John");
    assert.equal(formatDisplayName(null, "Doe"), "Doe");
    assert.equal(formatDisplayName(null, null), null);
    assert.equal(formatDisplayName("", "  ", "کاربر"), "کاربر");
    assert.equal(formatDisplayName("Ali", "Reza", "User"), "Ali Reza");
  });

  await t.test("stripThinkingBlocks strips all variants of reasoning blocks", () => {
    assert.equal(
      stripThinkingBlocks("<think>Let me reason about this...</think>The answer is 42."),
      "The answer is 42."
    );
    assert.equal(
      stripThinkingBlocks("<thinking>\nStep 1: analyze\nStep 2: compute\n</thinking>\nResult: OK"),
      "Result: OK"
    );
    assert.equal(
      stripThinkingBlocks("<THINK>hidden</THINK>visible"),
      "visible"
    );
    assert.equal(
      stripThinkingBlocks('<think class="thought-process" id="1">hidden</think>visible output'),
      "visible output"
    );
    assert.equal(
      stripThinkingBlocks("<reasoning>internal chain</reasoning>Final answer here."),
      "Final answer here."
    );
    assert.equal(
      stripThinkingBlocks("<thought>internal thought</thought>Direct response"),
      "Direct response"
    );
    assert.equal(
      stripThinkingBlocks("Some answer<think>truncated reasoning that never closes"),
      "Some answer"
    );
    assert.equal(
      stripThinkingBlocks("Normal response without any thinking blocks."),
      "Normal response without any thinking blocks."
    );
    assert.equal(stripThinkingBlocks(""), "");
  });

  await t.test("extractDetailsAndThinking extracts thinking blocks", () => {
    const text = "<think>internal reasoning</think>Public response";
    const [cleaned, extracted] = extractDetailsAndThinking(text);
    assert.equal(cleaned, "Public response");
    assert.equal(extracted, "<think>internal reasoning</think>");
  });
});

test("Core Utilities: Trigger Detector", async (t) => {
  const identity = {
    nameEn: "cosmagz",
    nameFa: "کسمگز",
    triggerNames: ["cosmagz", "کسمگز"],
  };
  const triggersCfg = {
    commands: ["ask"],
    mentionNames: true,
    replyToBot: true,
    privateChatAlways: true,
  };

  const makeDetector = () => {
    const detector = new TriggerDetector(identity, triggersCfg);
    detector.addBotUsername("cosmagz_bot");
    return detector;
  };

  await t.test("mention Persian name", () => {
    const d = makeDetector().evaluate({
      text: "کسمگز، نظرت درباره این چیه؟",
      isReplyToBot: false,
      chatType: "supergroup",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "mention");
    assert.ok(!d.cleanedText.includes("کسمگز"));
    assert.ok(d.cleanedText.includes("نظرت"));
  });

  await t.test("mention English name at start of message", () => {
    const d = makeDetector().evaluate({
      text: "COSMAGZ explain recursion",
      isReplyToBot: false,
      chatType: "group",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "mention");
    assert.equal(d.cleanedText, "explain recursion");
  });

  await t.test("mid-sentence name trigger", () => {
    const d = makeDetector().evaluate({
      text: "Hey COSMAGZ explain recursion",
      isReplyToBot: false,
      chatType: "group",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "mention");
    assert.equal(d.cleanedText, "Hey explain recursion");
  });

  await t.test("bot username mention", () => {
    const d = makeDetector().evaluate({
      text: "@cosmagz_bot what do you think?",
      isReplyToBot: false,
      chatType: "supergroup",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "mention");
  });

  await t.test("reply to bot triggers", () => {
    const d = makeDetector().evaluate({
      text: "چرا؟ بیشتر توضیح بده",
      isReplyToBot: true,
      chatType: "supergroup",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "reply");
  });

  await t.test("ask command with argument", () => {
    const d = makeDetector().evaluate({
      text: "/ask تفاوت TCP و UDP چیه",
      isReplyToBot: false,
      chatType: "supergroup",
      command: "/ask",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "command");
    assert.equal(d.cleanedText, "تفاوت TCP و UDP چیه");
  });

  await t.test("non-trigger command ignored", () => {
    const d = makeDetector().evaluate({
      text: "/help",
      isReplyToBot: false,
      chatType: "supergroup",
      command: "/help",
    });
    assert.equal(d.triggered, false);
  });

  await t.test("private chat always triggers", () => {
    const d = makeDetector().evaluate({
      text: "سلام ربات",
      isReplyToBot: false,
      chatType: "private",
    });
    assert.equal(d.triggered, true);
    assert.equal(d.reason, "private");
  });

  await t.test("group message without trigger ignored", () => {
    const d = makeDetector().evaluate({
      text: "سلام بچه‌ها امروز هوا خوبه",
      isReplyToBot: false,
      chatType: "supergroup",
    });
    assert.equal(d.triggered, false);
  });
});

test("Core Utilities: Message Splitting", async (t) => {
  await t.test("short message is not split", () => {
    const text = "Short message";
    const parts = splitMessage(text, 100);
    assert.deepEqual(parts, ["Short message"]);
  });

  await t.test("splits across line boundaries without exceeding limit", () => {
    const text = "Line 1\nLine 2\nLine 3\nLine 4";
    const parts = splitMessage(text, 15);
    for (const part of parts) {
      assert.ok(part.length <= 15, `Part length ${part.length} exceeds limit 15`);
    }
    assert.ok(parts.length > 1);
  });

  await t.test("balances code fences across chunks", () => {
    const codeBlock = "```typescript\nconst a = 1;\nconst b = 2;\nconst c = 3;\n```";
    const parts = splitMessage(codeBlock, 30);
    assert.ok(parts.length >= 2);
    // First part must close the code block
    assert.ok(parts[0].endsWith("```"));
    // Second part must reopen the code block
    assert.ok(parts[1].startsWith("```"));
  });

  await t.test("hard slices oversized line when line exceeds limit", () => {
    const longLine = "a".repeat(50);
    const parts = splitMessage(longLine, 20);
    assert.equal(parts.length, 3);
    assert.equal(parts[0].length, 20);
    assert.equal(parts[1].length, 20);
    assert.equal(parts[2].length, 10);
  });
});

test("Core Utilities: Prompt Builder", async (t) => {
  const identity = {
    nameEn: "cosmagz",
    displayNameFa: "کسمگز",
    developerEn: "Arshia",
    developerFa: "عرشیا",
  };
  const personality = {
    tone: "friendly",
    humor: "medium",
    formality: "casual",
    responseLength: "concise",
    emojiUsage: "default",
  };

  const builder = new PromptBuilder(identity, personality);

  await t.test("builds system prompt with identity and rules", () => {
    const prompt = builder.buildSystemPrompt({
      chatTitle: "Dev Chat",
      chatType: "supergroup",
      language: "fa",
      displayNameOfUser: "Ali",
    });

    assert.ok(prompt.includes("«کسمگز»"));
    assert.ok(prompt.includes("cosmagz"));
    assert.ok(prompt.includes("Arshia"));
    assert.ok(prompt.includes("عرشیا"));
    assert.ok(prompt.includes("Dev Chat"));
    assert.ok(prompt.includes("Persian"));
    assert.ok(prompt.includes("Ali"));
  });

  await t.test("respects personality override (e.g. group custom tone and emoji rule)", () => {
    const prompt = builder.buildSystemPrompt({
      personalityOverride: {
        tone: "nerd",
        emojiUsage: "none",
        customStyleInstructions: "Always talk like a scientist",
      },
    });

    assert.ok(prompt.includes("geeky"));
    assert.ok(prompt.includes("DO NOT use any emojis"));
    assert.ok(prompt.includes("Always talk like a scientist"));
  });

  await t.test("builds memory block formatted with bullets", () => {
    const block = builder.buildMemoryBlock(["User likes Python", "User lives in Tehran"]);
    assert.ok(block.includes("- User likes Python"));
    assert.ok(block.includes("- User lives in Tehran"));
  });

  await t.test("assembles chat messages within character budget", () => {
    const history = [
      PromptBuilder.formatHistoryLine({
        displayName: "User1",
        text: "Old message that should be dropped if over budget",
        fromBot: false,
      }),
      PromptBuilder.formatHistoryLine({
        displayName: "cosmagz",
        text: "Recent assistant reply",
        fromBot: true,
      }),
    ];

    const messages = builder.assemble({
      systemPrompt: "System prompt here",
      memoryBlock: "",
      history,
      replyContextLines: ["User1: Context from replied message"],
      currentMessage: "Current message to answer",
      charBudget: 200,
    });

    assert.ok(messages.length >= 2);
    assert.equal(messages[0].role, "system");
    assert.equal(messages[messages.length - 1].role, "user");
    assert.equal(messages[messages.length - 1].content, "Current message to answer");
  });
});
