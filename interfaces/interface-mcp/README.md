# interface-mcp

CreativeWorkshop for AI agents, over the [Model Context Protocol](https://modelcontextprotocol.io).
The same five verbs as the `cw` command, as five tools:

| Tool | Does |
| :--- | :--- |
| `search` | find utilities by words or by type (`in_type`, `out_type`) |
| `describe` | what a utility does, its ports, every setting with limits and defaults |
| `plan` | what will happen, and what is already cached, without running anything |
| `run` | run a utility or a recipe file on one or more files |
| `inspect` | a file's properties |

An agent never needs to know a tool by name. It searches for what it wants done, reads the
contract, plans, and runs. Every error comes back as `error@1` (`code`, `message`, `where`,
`fix`) with `isError: true`, so the agent can read the fix and try again.

## Use it

**Claude Desktop:** download `creative-workshop.mcpb` from the
[latest release](https://github.com/imagine-art/CreativeWorkshop-for-Agents/releases/latest) and open it.

Point any MCP client at `bin/cw-mcp` on macOS/Linux, or `bin\cw-mcp.cmd` on Windows (stdio). You need [uv](https://github.com/astral-sh/uv), as for `cw`.

macOS / Linux:

```json
{
  "mcpServers": {
    "creative-workshop": {
      "command": "/path/to/CreativeWorkshop-for-Agents/bin/cw-mcp",
      "env": { "CW_WORKSPACE": "/path/to/your/project" }
    }
  }
}
```

Windows:

```json
{
  "mcpServers": {
    "creative-workshop": {
      "command": "C:\\path\\to\\CreativeWorkshop-for-Agents\\bin\\cw-mcp.cmd",
      "env": { "CW_WORKSPACE": "C:\\path\\to\\your\\project" }
    }
  }
}
```

Claude Code:
- macOS / Linux: `claude mcp add creative-workshop -e CW_WORKSPACE=$PWD -- /path/to/CreativeWorkshop-for-Agents/bin/cw-mcp`
- Windows (PowerShell): `claude mcp add creative-workshop -e CW_WORKSPACE=$PWD -- C:\path\to\CreativeWorkshop-for-Agents\bin\cw-mcp.cmd`

## Safety

- **Workspace.** Relative paths start in `CW_WORKSPACE` (default: the folder the server was
  started in). Results are written to `output_dir` (default `cw-out`), and a path that leaves the
  workspace is refused with `output.outside-workspace`. Existing files are preserved by
  numbering new outputs when names collide. Inputs and recipe files can be read outside the workspace.
- **Clean protocol.** Only protocol messages go to stdout. Everything else goes to stderr.
- **Same sandbox as `cw`.** Each tool runs in its own environment. Network blocking for
  `network: none` requires macOS with `sandbox-exec` available.
- **Tools stay invisible.** Results name utilities, not tools. Pass `explain: true` to also see
  which tool did each step, its version and licence.

## Try it by hand

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"blur"}}}' \
  | bin/cw-mcp
```

## Notes for maintainers

- It is a normal machine: it implements `interface@1` and is chosen in `assembly/mcp.yaml`.
  No engine file changed. `assembly/default.yaml` and the `cw` command are untouched.
- Standard library only. The CLI's small helpers are copied, not imported (rule R4).
- Tests: `tests/test_mcp.py`, including a scripted stdio session against the real server.
