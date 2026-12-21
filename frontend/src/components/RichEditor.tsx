"use client";

import { useEffect, useMemo } from "react";
import { Extension, type Content } from "@tiptap/core";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import {
  canonicalToTipTap,
  tipTapToCanonical,
  type CanonicalContentJson,
  type TipTapNode,
} from "@/lib/editorBlocks";

/**
 * Custom TipTap extension attaching a stable `blockId` UUID attribute
 * to paragraph, heading, and listItem nodes so comments & citations survive
 * edits and paragraph moves without reattaching to unrelated text.
 */
const BlockIdExtension = Extension.create({
  name: "blockId",
  addGlobalAttributes() {
    return [
      {
        types: ["paragraph", "heading", "listItem"],
        attributes: {
          blockId: {
            default: null,
            parseHTML: (element) => element.getAttribute("data-block-id"),
            renderHTML: (attributes) => {
              if (!attributes.blockId) return {};
              return { "data-block-id": attributes.blockId };
            },
          },
          styleHint: {
            default: null,
            parseHTML: (element) => element.getAttribute("data-style-hint"),
            renderHTML: (attributes) => {
              if (!attributes.styleHint) return {};
              return { "data-style-hint": attributes.styleHint };
            },
          },
        },
      },
    ];
  },
});

interface RichEditorProps {
  initialContent: CanonicalContentJson;
  revisionKey: string;
  editable: boolean;
  canComment: boolean;
  commentedBlockIds: Set<string>;
  highlightedBlockId?: string | null;
  onChangeContent: (next: CanonicalContentJson) => void;
  onCaptureSelectionForComment: (sel: { blockId: string | null; quote: string }) => void;
  onCaptureSelectionForAI?: (sel: { blockId: string | null; quote: string }) => void;
}

export default function RichEditor({
  initialContent,
  revisionKey,
  editable,
  canComment,
  commentedBlockIds,
  highlightedBlockId,
  onChangeContent,
  onCaptureSelectionForComment,
  onCaptureSelectionForAI,
}: RichEditorProps) {
  const initialDoc = useMemo(
    () => canonicalToTipTap(initialContent),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [revisionKey]
  );

  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3] },
      }),
      BlockIdExtension,
    ],
    content: initialDoc as Content,
    editable,
    immediatelyRender: false,
    onUpdate: ({ editor: ed }) => {
      onChangeContent(tipTapToCanonical(ed.getJSON() as TipTapNode));
    },
  });

  useEffect(() => {
    if (!editor) return;
    editor.setEditable(editable);
  }, [editor, editable]);

  // Reset editor document only when switching branches / loading a fresh revision key.
  useEffect(() => {
    if (!editor) return;
    editor.commands.setContent(initialDoc as Content, { emitUpdate: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor, revisionKey]);

  // Highlight blocks that have open comments or are currently focused from a comment card.
  useEffect(() => {
    if (!editor) return;
    const dom = editor.view.dom;
    const els = dom.querySelectorAll<HTMLElement>("[data-block-id]");
    els.forEach((el) => {
      const id = el.getAttribute("data-block-id") ?? "";
      el.classList.toggle("block-has-comment", commentedBlockIds.has(id));
      el.classList.toggle("block-highlighted", Boolean(highlightedBlockId && id === highlightedBlockId));
    });
  }, [editor, commentedBlockIds, highlightedBlockId, initialDoc]);

  function findActiveBlockId(): string | null {
    if (!editor) return null;
    const { $from } = editor.state.selection;
    for (let depth = $from.depth; depth >= 1; depth -= 1) {
      const node = $from.node(depth);
      const bid = node.attrs?.blockId as string | undefined;
      if (bid) return bid;
    }
    return null;
  }

  function handleMoveTopLevelBlock(direction: "up" | "down") {
    if (!editor || !editable) return;
    const json = tipTapToCanonical(editor.getJSON() as TipTapNode);
    const activeId = findActiveBlockId();
    if (!activeId) return;

    const idx = json.blocks.findIndex((b) => b.block_id === activeId);
    if (idx === -1) return;
    const targetIdx = direction === "up" ? idx - 1 : idx + 1;
    if (targetIdx < 0 || targetIdx >= json.blocks.length) return;

    const reordered = [...json.blocks];
    const [moved] = reordered.splice(idx, 1);
    reordered.splice(targetIdx, 0, moved);

    const nextCanonical: CanonicalContentJson = { schema_version: 2, blocks: reordered };
    editor.commands.setContent(canonicalToTipTap(nextCanonical) as Content, { emitUpdate: true });
    onChangeContent(nextCanonical);
  }

  function handleCommentClick() {
    if (!editor) return;
    const { from, to } = editor.state.selection;
    const quote = editor.state.doc.textBetween(from, to, " ").trim();
    const blockId = findActiveBlockId();
    onCaptureSelectionForComment({ blockId, quote });
  }

  function handleAIRewriteClick() {
    if (!editor || !onCaptureSelectionForAI) return;
    const { from, to } = editor.state.selection;
    const quote = editor.state.doc.textBetween(from, to, " ").trim();
    const blockId = findActiveBlockId();
    onCaptureSelectionForAI({ blockId, quote });
  }

  if (!editor) {
    return <p className="muted">Initializing editor...</p>;
  }

  return (
    <div>
      <div className="editor-toolbar" role="toolbar" aria-label="Document formatting">
        {editable ? (
          <>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("heading", { level: 1 }) ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleHeading({ level: 1 }).run()}
            >
              H1
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("heading", { level: 2 }) ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleHeading({ level: 2 }).run()}
            >
              H2
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("paragraph") ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().setParagraph().run()}
            >
              P
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("bold") ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleBold().run()}
            >
              <strong>B</strong>
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("italic") ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleItalic().run()}
            >
              <em>I</em>
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("bulletList") ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleBulletList().run()}
            >
              • List
            </button>
            <button
              type="button"
              className={`btn btn-sm ${editor.isActive("orderedList") ? "btn-primary" : ""}`}
              onClick={() => editor.chain().focus().toggleOrderedList().run()}
            >
              1. List
            </button>
            <button
              type="button"
              className="btn btn-sm"
              title="Move active block up (keeps block ID & comments)"
              onClick={() => handleMoveTopLevelBlock("up")}
            >
              ↑ Move
            </button>
            <button
              type="button"
              className="btn btn-sm"
              title="Move active block down (keeps block ID & comments)"
              onClick={() => handleMoveTopLevelBlock("down")}
            >
              ↓ Move
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => editor.chain().focus().undo().run()}
              disabled={!editor.can().undo()}
            >
              Undo
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => editor.chain().focus().redo().run()}
              disabled={!editor.can().redo()}
            >
              Redo
            </button>
          </>
        ) : (
          <span className="badge badge-warn">Read-only (reviewer)</span>
        )}
        {canComment || (editable && onCaptureSelectionForAI) ? (
          <div style={{ display: "flex", gap: "0.3rem", marginLeft: "auto" }}>
            {editable && onCaptureSelectionForAI ? (
              <button type="button" className="btn btn-sm" onClick={handleAIRewriteClick}>
                + AI Rewrite
              </button>
            ) : null}
            {canComment ? (
              <button type="button" className="btn btn-sm" onClick={handleCommentClick}>
                + Comment on Selection
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
      <div className="editor-surface">
        <EditorContent editor={editor} />
      </div>
    </div>
  );
}
