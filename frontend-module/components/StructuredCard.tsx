import { Component, useContext, useMemo, type ReactNode } from "react";
import clsx from "clsx";
import { Braces, Copy } from "lucide-react";
import {
  OutputRenderers,
  type Citation,
  type OutputRenderContext,
  type OutputTypeInfo,
} from "../core";
import { CitationBadge } from "./Citations";

export interface StructuredCardProps {
  runId: string;
  outputType: string;
  outputTypes?: readonly OutputTypeInfo[];
  output: Record<string, unknown>;
  citations: readonly Citation[];
  copy: (text: string) => void;
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
}

export function escapeJsonPointer(segment: string): string {
  return segment.replace(/~/g, "~0").replace(/\//g, "~1");
}

function buildPathCitationMap(citations: readonly Citation[]): Map<string, Citation[]> {
  const byPath = new Map<string, Citation[]>();
  for (const citation of citations) {
    if (!citation.paths?.length) continue;
    for (const pointer of citation.paths) {
      let list = byPath.get(pointer);
      if (!list) {
        list = [];
        byPath.set(pointer, list);
      }
      if (!list.some((existing) => existing.number === citation.number)) {
        list.push(citation);
      }
    }
  }
  for (const list of byPath.values()) {
    list.sort((a, b) => a.number - b.number);
  }
  return byPath;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

interface CitationBadgesProps {
  citations?: readonly Citation[];
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
}

function FieldCitations({ citations, onOpenOriginal, onSelectSource }: CitationBadgesProps) {
  if (!citations || citations.length === 0) return null;
  return (
    <span className="struct-citations">
      {citations.map((citation) => (
        <CitationBadge
          key={`${citation.number}:${citation.document_id}:${citation.chunk_id}`}
          citation={citation}
          onOpenOriginal={onOpenOriginal}
          onSelectSource={onSelectSource}
        />
      ))}
    </span>
  );
}

interface RenderNodeProps {
  value: unknown;
  pointer: string;
  byPath: Map<string, Citation[]>;
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
}

function StructuredObjectFields({
  record,
  basePointer,
  byPath,
  onOpenOriginal,
  onSelectSource,
}: {
  record: Record<string, unknown>;
  basePointer: string;
  byPath: Map<string, Citation[]>;
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
}) {
  const entries = Object.entries(record);
  if (entries.length === 0) {
    return <code className="struct-literal struct-empty">{"{}"}</code>;
  }
  return (
    <>
      {entries.map(([key, val]) => {
        const childPointer = `${basePointer}/${escapeJsonPointer(key)}`;
        const fieldCitations = byPath.get(childPointer);
        return (
          <div className="struct-field" key={childPointer} data-json-pointer={childPointer}>
            <div className="struct-key">
              <span className="struct-key-name">{key}</span>
              <FieldCitations
                citations={fieldCitations}
                onOpenOriginal={onOpenOriginal}
                onSelectSource={onSelectSource}
              />
            </div>
            <div className="struct-val">
              <StructuredValue
                value={val}
                pointer={childPointer}
                byPath={byPath}
                onOpenOriginal={onOpenOriginal}
                onSelectSource={onSelectSource}
              />
            </div>
          </div>
        );
      })}
    </>
  );
}

function StructuredValue({
  value,
  pointer,
  byPath,
  onOpenOriginal,
  onSelectSource,
}: RenderNodeProps) {
  if (value === null) {
    return <code className="struct-literal struct-null">null</code>;
  }
  if (typeof value === "boolean") {
    return (
      <code className={clsx("struct-literal", "struct-bool", value ? "is-true" : "is-false")}>
        {String(value)}
      </code>
    );
  }
  if (typeof value === "number") {
    return <code className="struct-literal struct-num">{String(value)}</code>;
  }
  if (typeof value === "string") {
    return <span className="struct-text">{value}</span>;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return <code className="struct-literal struct-empty">[]</code>;
    }
    return (
      <div className="struct-sublist">
        {value.map((item, idx) => {
          const itemPointer = `${pointer}/${idx}`;
          const itemCitations = byPath.get(itemPointer);
          if (isPlainObject(item)) {
            return (
              <div className="struct-subitem" key={itemPointer} data-json-pointer={itemPointer}>
                {itemCitations && itemCitations.length > 0 && (
                  <div className="struct-subitem-head">
                    <span className="struct-subitem-index">#{idx + 1}</span>
                    <FieldCitations
                      citations={itemCitations}
                      onOpenOriginal={onOpenOriginal}
                      onSelectSource={onSelectSource}
                    />
                  </div>
                )}
                <div className="struct-nested">
                  <StructuredObjectFields
                    record={item}
                    basePointer={itemPointer}
                    byPath={byPath}
                    onOpenOriginal={onOpenOriginal}
                    onSelectSource={onSelectSource}
                  />
                </div>
              </div>
            );
          }
          return (
            <div
              className="struct-subitem struct-subitem-inline"
              key={itemPointer}
              data-json-pointer={itemPointer}
            >
              <StructuredValue
                value={item}
                pointer={itemPointer}
                byPath={byPath}
                onOpenOriginal={onOpenOriginal}
                onSelectSource={onSelectSource}
              />
              <FieldCitations
                citations={itemCitations}
                onOpenOriginal={onOpenOriginal}
                onSelectSource={onSelectSource}
              />
            </div>
          );
        })}
      </div>
    );
  }
  if (isPlainObject(value)) {
    if (Object.keys(value).length === 0) {
      return <code className="struct-literal struct-empty">{"{}"}</code>;
    }
    return (
      <div className="struct-nested">
        <StructuredObjectFields
          record={value}
          basePointer={pointer}
          byPath={byPath}
          onOpenOriginal={onOpenOriginal}
          onSelectSource={onSelectSource}
        />
      </div>
    );
  }
  return <span className="struct-text">{String(value)}</span>;
}

interface DefaultBodyProps {
  output: Record<string, unknown>;
  byPath: Map<string, Citation[]>;
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
}

function DefaultStructuredBody({
  output,
  byPath,
  onOpenOriginal,
  onSelectSource,
}: DefaultBodyProps) {
  if (Object.keys(output).length === 0) {
    return (
      <div className="struct-grid">
        <div className="struct-empty-root">
          <code className="struct-literal struct-empty">{"{}"}</code>
          <span>空对象</span>
        </div>
      </div>
    );
  }
  return (
    <div className="struct-grid">
      <StructuredObjectFields
        record={output}
        basePointer=""
        byPath={byPath}
        onOpenOriginal={onOpenOriginal}
        onSelectSource={onSelectSource}
      />
    </div>
  );
}

interface CustomOutputProps extends DefaultBodyProps {
  outputType: string;
  citations: readonly Citation[];
}

function RenderCustomOutput({
  outputType,
  output,
  citations,
  byPath,
  onOpenOriginal,
  onSelectSource,
}: CustomOutputProps) {
  const renderers = useContext(OutputRenderers);
  for (const render of renderers) {
    const ctx: OutputRenderContext = {
      output_type: outputType,
      output: structuredClone(output),
      citations: structuredClone(citations),
      openOriginal: (citationNumber: number) => {
        void onOpenOriginal(citationNumber);
      },
    };
    const view = render(ctx);
    if (view != null) {
      return <div className="struct-custom-body">{view}</div>;
    }
  }
  return (
    <DefaultStructuredBody
      output={output}
      byPath={byPath}
      onOpenOriginal={onOpenOriginal}
      onSelectSource={onSelectSource}
    />
  );
}

interface OutputBoundaryProps {
  resetKey: string;
  fallback: ReactNode;
  children: ReactNode;
}

interface OutputBoundaryState {
  failed: boolean;
  resetKey: string;
}

class StructuredOutputBoundary extends Component<OutputBoundaryProps, OutputBoundaryState> {
  state: OutputBoundaryState = { failed: false, resetKey: this.props.resetKey };

  static getDerivedStateFromError(): Partial<OutputBoundaryState> {
    return { failed: true };
  }

  static getDerivedStateFromProps(
    props: OutputBoundaryProps,
    state: OutputBoundaryState,
  ): Partial<OutputBoundaryState> | null {
    if (props.resetKey !== state.resetKey) {
      return { failed: false, resetKey: props.resetKey };
    }
    return null;
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export function StructuredCard({
  runId,
  outputType,
  outputTypes,
  output,
  citations,
  copy,
  onOpenOriginal,
  onSelectSource,
}: StructuredCardProps) {
  const renderers = useContext(OutputRenderers);
  const byPath = useMemo(() => buildPathCitationMap(citations), [citations]);
  const rootCitations = byPath.get("");
  const meta = outputTypes?.find((item) => item.name === outputType);
  const formattedJson = useMemo(() => JSON.stringify(output, null, 2), [output]);
  const resetKey = useMemo(
    () => JSON.stringify([runId, outputType, formattedJson, citations.length, renderers.length]),
    [runId, outputType, formattedJson, citations.length, renderers.length],
  );

  const fallback = (
    <DefaultStructuredBody
      output={output}
      byPath={byPath}
      onOpenOriginal={onOpenOriginal}
      onSelectSource={onSelectSource}
    />
  );

  return (
    <section
      className="struct-card"
      data-output-type={outputType}
      aria-label={`结构化终稿：${meta?.description || outputType}`}
    >
      <header className="struct-header">
        <div className="struct-title">
          <Braces size={15} className="struct-title-icon" aria-hidden="true" />
          <span>{meta?.description || "结构化终稿"}</span>
          {outputType && <code className="struct-type-tag">{outputType}</code>}
          <FieldCitations
            citations={rootCitations}
            onOpenOriginal={onOpenOriginal}
            onSelectSource={onSelectSource}
          />
        </div>
        <button
          type="button"
          className="copy-mini struct-copy-btn"
          onClick={() => copy(formattedJson)}
        >
          <Copy size={13} aria-hidden="true" />
          <span>复制 JSON</span>
        </button>
      </header>
      <StructuredOutputBoundary resetKey={resetKey} fallback={fallback}>
        <RenderCustomOutput
          outputType={outputType}
          output={output}
          citations={citations}
          byPath={byPath}
          onOpenOriginal={onOpenOriginal}
          onSelectSource={onSelectSource}
        />
      </StructuredOutputBoundary>
    </section>
  );
}
