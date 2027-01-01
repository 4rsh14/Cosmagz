// Safe Telegram message splitting.
// - Never exceeds limit (default 4000 chars)
// - Prefers line boundaries; hard-slices oversized lines as fallback
// - Keeps ``` and <pre> fences balanced across parts

const FENCE = "```";
const PRE_OPEN = "<pre>";
const PRE_CLOSE = "</pre>";

function sliceLongLine(line: string, limit = 4000): string[] {
  const pieces: string[] = [];
  for (let i = 0; i < line.length; i += limit) {
    pieces.push(line.slice(i, i + limit));
  }
  return pieces;
}

export function splitMessage(text: string, limit = 4000): string[] {
  let cleaned = text.replace(/^\n+|\n+$/g, "");
  if (!cleaned) {
    return [""];
  }
  if (cleaned.length <= limit) {
    return [cleaned];
  }

  const parts: string[] = [];
  let current: string[] = [];
  let currentLen = 0;
  let fenceOpen = false;
  let preOpen = false;

  const flush = (isFinal: boolean) => {
    let body = current.join("\n").replace(/^\n+|\n+$/g, "");
    const wasFence = fenceOpen;
    const wasPre = preOpen;
    if (wasFence) {
      body += `\n${FENCE}`;
    }
    if (wasPre) {
      body += `\n${PRE_CLOSE}`;
    }
    if (body.trim()) {
      parts.push(body);
    }
    if (isFinal) {
      current = [];
      currentLen = 0;
      fenceOpen = false;
      preOpen = false;
    } else if (wasFence || wasPre) {
      const reopen: string[] = [];
      let reopenLen = 0;
      if (wasFence) {
        reopen.push(FENCE);
        reopenLen += FENCE.length;
      }
      if (wasPre) {
        reopen.push(PRE_OPEN);
        reopenLen += PRE_OPEN.length;
      }
      current = reopen;
      currentLen = reopenLen;
    } else {
      current = [];
      currentLen = 0;
    }
  };

  const lines = cleaned.split("\n");
  for (const line of lines) {
    const stripped = line.trim();
    if (stripped.startsWith(FENCE)) {
      fenceOpen = !fenceOpen;
    }
    if (stripped.includes(PRE_OPEN)) {
      preOpen = true;
    }
    if (stripped.includes(PRE_CLOSE)) {
      preOpen = false;
    }

    const pieces = line.length <= limit ? [line] : sliceLongLine(line, limit);

    for (const piece of pieces) {
      let extra = piece.length + (current.length > 0 ? 1 : 0);
      if (current.length > 0 && currentLen + extra > limit) {
        flush(false);
        extra = piece.length + (current.length > 0 ? 1 : 0);
      }
      current.push(piece);
      currentLen += extra;
    }
  }

  flush(true);
  const nonEmptyParts = parts.filter((p) => p.trim().length > 0);
  return nonEmptyParts.length > 0 ? nonEmptyParts : [cleaned.slice(0, limit)];
}
