export interface BlockRun {
  text: string;
  marks: Array<"bold" | "italic">;
}

export interface CanonicalBlock {
  block_id: string;
  type: "heading" | "paragraph" | "bullet_item" | "numbered_item";
  style?: string;
  level?: number;
  text: string;
  runs?: BlockRun[];
}

export interface CanonicalContentJson {
  schema_version: number;
  blocks: CanonicalBlock[];
}

export interface TipTapNode {
  type: string;
  attrs?: Record<string, unknown>;
  content?: TipTapNode[];
  marks?: Array<{ type: string }>;
  text?: string;
}

function generateId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `blk-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

function blockRunsToTipTapInline(block: CanonicalBlock): TipTapNode[] {
  if (block.runs && block.runs.length > 0) {
    return block.runs
      .filter((r) => r.text.length > 0)
      .map((r) => {
        const node: TipTapNode = { type: "text", text: r.text };
        if (r.marks && r.marks.length > 0) {
          node.marks = r.marks.map((m) => ({ type: m }));
        }
        return node;
      });
  }
  if (!block.text) return [];
  return [{ type: "text", text: block.text }];
}

/** Convert backend canonical block JSON -> TipTap/ProseMirror doc JSON (preserving blockIds). */
export function canonicalToTipTap(content: CanonicalContentJson): TipTapNode {
  const docContent: TipTapNode[] = [];
  const blocks = content.blocks ?? [];
  let i = 0;

  while (i < blocks.length) {
    const b = blocks[i];
    if (b.type === "bullet_item" || b.type === "numbered_item") {
      const listType = b.type === "bullet_item" ? "bulletList" : "orderedList";
      const items: TipTapNode[] = [];
      while (i < blocks.length && blocks[i].type === b.type) {
        const item = blocks[i];
        items.push({
          type: "listItem",
          attrs: { blockId: item.block_id || generateId() },
          content: [
            {
              type: "paragraph",
              attrs: { blockId: item.block_id || generateId() },
              content: blockRunsToTipTapInline(item),
            },
          ],
        });
        i += 1;
      }
      docContent.push({ type: listType, content: items });
      continue;
    }

    if (b.type === "heading") {
      const level = Math.min(Math.max(b.level ?? 2, 1), 3);
      docContent.push({
        type: "heading",
        attrs: {
          level,
          blockId: b.block_id || generateId(),
          styleHint: b.style ?? (level === 1 ? "Title" : `Heading${level}`),
        },
        content: blockRunsToTipTapInline(b),
      });
    } else {
      docContent.push({
        type: "paragraph",
        attrs: { blockId: b.block_id || generateId() },
        content: blockRunsToTipTapInline(b),
      });
    }
    i += 1;
  }

  if (docContent.length === 0) {
    docContent.push({
      type: "paragraph",
      attrs: { blockId: generateId() },
      content: [],
    });
  }

  return { type: "doc", content: docContent };
}

function extractInlineRuns(nodes: TipTapNode[] | undefined): {
  runs: BlockRun[];
  text: string;
} {
  const runs: BlockRun[] = [];
  if (!nodes) return { runs, text: "" };

  for (const n of nodes) {
    if (n.type !== "text" || !n.text) continue;
    const marks: Array<"bold" | "italic"> = [];
    if (n.marks) {
      for (const m of n.marks) {
        if ((m.type === "bold" || m.type === "italic") && !marks.includes(m.type)) {
          marks.push(m.type);
        }
      }
    }
    const prev = runs[runs.length - 1];
    if (
      prev &&
      prev.marks.length === marks.length &&
      prev.marks.every((m, idx) => m === marks[idx])
    ) {
      prev.text += n.text;
    } else {
      runs.push({ text: n.text, marks });
    }
  }

  const text = runs.map((r) => r.text).join("");
  return { runs, text };
}

/** Convert TipTap/ProseMirror doc JSON -> backend canonical block JSON with unique block_ids. */
export function tipTapToCanonical(doc: TipTapNode): CanonicalContentJson {
  const seen = new Set<string>();
  const blocks: CanonicalBlock[] = [];

  const uniqueId = (raw: unknown): string => {
    const candidate = typeof raw === "string" && raw.trim() ? raw.trim() : "";
    if (candidate && !seen.has(candidate)) {
      seen.add(candidate);
      return candidate;
    }
    const fresh = generateId();
    seen.add(fresh);
    return fresh;
  };

  for (const node of doc.content ?? []) {
    if (node.type === "heading") {
      const level = Math.min(Math.max(Number(node.attrs?.level ?? 2), 1), 3);
      const { runs, text } = extractInlineRuns(node.content);
      const styleHint =
        typeof node.attrs?.styleHint === "string" && node.attrs.styleHint
          ? node.attrs.styleHint
          : level === 1
          ? "Title"
          : `Heading${level}`;
      blocks.push({
        block_id: uniqueId(node.attrs?.blockId),
        type: "heading",
        level,
        style: styleHint,
        text,
        runs,
      });
    } else if (node.type === "paragraph") {
      const { runs, text } = extractInlineRuns(node.content);
      if (!text.trim() && (doc.content?.length ?? 0) > 1) {
        continue;
      }
      blocks.push({
        block_id: uniqueId(node.attrs?.blockId),
        type: "paragraph",
        style: "Normal",
        text,
        runs,
      });
    } else if (node.type === "bulletList" || node.type === "orderedList") {
      const itemType = node.type === "bulletList" ? "bullet_item" : "numbered_item";
      for (const li of node.content ?? []) {
        const innerPara = li.content?.[0];
        const { runs, text } = extractInlineRuns(innerPara?.content);
        const bid = uniqueId(li.attrs?.blockId ?? innerPara?.attrs?.blockId);
        blocks.push({
          block_id: bid,
          type: itemType,
          style: itemType === "bullet_item" ? "ListBullet" : "ListNumber",
          text,
          runs,
        });
      }
    }
  }

  return { schema_version: 2, blocks };
}
