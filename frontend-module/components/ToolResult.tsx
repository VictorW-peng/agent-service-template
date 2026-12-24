import { Component, useContext } from "react";
import { ToolRenderers, type ToolCall } from "../core";

function DefaultOutput({ output }: { output: unknown }) {
  return <pre>{typeof output === "string" ? output : JSON.stringify(output, null, 2)}</pre>;
}

function RenderOutput({ tool }: { tool: ToolCall }) {
  const { initiator, source, name, status, output, output_status } = tool;
  for (const render of useContext(ToolRenderers)) {
    const view = render({ initiator, source, name, status, output: structuredClone(output), output_status });
    if (view != null) return view;
  }
  return <DefaultOutput output={output} />;
}

export class ToolResult extends Component<{ tool: ToolCall }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    const { tool } = this.props;
    return this.state.failed ? <DefaultOutput output={tool.output} /> : <RenderOutput tool={tool} />;
  }
}
