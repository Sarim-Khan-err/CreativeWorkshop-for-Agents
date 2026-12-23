# provider-protocol@1

A provider is a **process**, in any language, speaking JSON-RPC 2.0 over stdio:
one JSON object per line in, one JSON object per line out.
Anything else a provider prints is not a reply: it goes to the provider's log.

## Methods

### `describe` → what the provider can do
```json
{"jsonrpc":"2.0","id":1,"method":"describe"}
{"jsonrpc":"2.0","id":1,"result":{"provider":"pillow","upstream_version":"13.0.0","bindings":["image.adjust.invert@1"]}}
```

### `invoke` → run one capability
```json
{"jsonrpc":"2.0","id":2,"method":"invoke","params":{
  "capability": "image.adjust.invert@1",
  "inputs":   {"image": {"path": "/abs/in.png", "format": "png"}},
  "settings": {},
  "output_dir": "/abs/workspace/step-1"}}
{"jsonrpc":"2.0","id":2,"result":{"outputs":{
  "image": {"path": "/abs/workspace/step-1/image.png", "format": "png", "props": {"width": 640, "height": 480}}}}}
```
- Settings arrive **complete and validated** (defaults filled in by the pipeline). Providers stay simple.
- Files never travel over the wire: only paths. Outputs are written inside `output_dir` only.

### Errors
Standard JSON-RPC errors; `data` follows `error@1` (`code`, `message`, `fix`).
