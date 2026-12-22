# Local threads with MLX Worker

The ACP executable runs an independent, read-only agent. It sends prompts
and selected document contents to the specified MLX LM server. Each
session selects from the configured models and has no cloud fallback. MCP delegation remains
available separately for tested code changes.

## T3 Code

1. Start the MLX LM server. Check `curl http://127.0.0.1:8080/v1/models`.
   Choose an installed model that supports chat templates and tool calls.
2. In Settings → Providers, add a local ACP provider using manual entry.
   Set the executable to the absolute path of `bin/mlx-worker-acp` in this checkout.
3. Supply these arguments as separate values, replacing the examples.

```text
--model
/absolute/path/to/your/4bit-model
--model
/absolute/path/to/another/4bit-model
--read-dir
/absolute/path/to/documents
```

4. Start a new thread with this provider and select a model from the picker.
   Ask it to list the available files and summarize a short document.
   Check the file activity and the model server log.

`--model` is required. The first entry is the default for new sessions.
Repeat the flag for each additional choice. Each entry accepts a
server-side path or model ID. Prefer
a path to existing weights for offline use. A repository ID can trigger
a download on the server. Another model on the same server can cause
MLX LM to unload and reload weights. Wait for a turn to finish before
switching models. Switching keeps the current session's history, so use
fresh threads with the same prompt for independent comparisons.

The URL defaults to loopback. Pass
`--url https://my-server.my-tailnet.ts.net:8443` for a trusted remote
server. Keep the server private.

## Scope and limits

- Without `--read-dir`, the agent has no tools. With it, **every thread
  using this provider can read that folder**. Use a dedicated folder
  containing only documents intended for this model. The thread's project
  directory does not change this grant.
- The model can list up to 500 visible regular files and read individual
  UTF-8 files up to 256 KiB. No subdirectories, symlinks, shell commands,
  edits or external MCP tools. The agent reports file activity and sends
  the completed message to the client. T3 stores thread history.
- Session context lives in memory. Restarting the agent loses that context.
  Large documents and repeated reads must fit the model's context window.
  Each turn allows ten model requests with up to 4,096 output tokens each.
  Cancellation discards the response but MLX may finish an in-flight request.
