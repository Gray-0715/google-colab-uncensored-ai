# Muse Glimmer Colab launcher

Open **Colab Cloud GPU** from Start. **ON** opens the existing Colab notebook in Firefox and starts the Windows inference bridge. Connect and run the notebook in Firefox. **Open T3 Code** brings the desktop app forward. Select **OpenCode → Muse Glimmer 1.5 30B (Colab)** to chat. DeepSeek Harness can be opened on demand as a backup.

## Runtime

The standalone notebook selects the AtomicChat Muse Glimmer 1.5 30B text GGUF. It verifies the model file, actual context, single inference slot, and full CUDA layer offload before reporting readiness.

| Detected VRAM | Quant | Context |
| --- | --- | ---: |
| At least 60 GB | Q8_0 | 65,536 by default, 131,072 selectable in the notebook |
| At least 36 GB and below 60 GB | Q4_K_M | 65,536 with a 32,768 fallback if VRAM is tight |
| At least 22 GB and below 36 GB | Q4_K_M | 32,768 |
| At least 12 GB and below 22 GB | Q2_K with Q8_0 KV cache | 16,384 |

The Q2_K tier publishes an amber fallback warning. The notebook starts llama-server at Colab loopback port 8080 and its authenticated control relay at loopback port 8081. It publishes a fresh tunnel origin and bearer to a private runtime file. The Windows app reads that file through Google Colab CLI`s authenticated contents connection. It validates the run and leaves credentials in memory. If needed, the notebook can reveal a one-session pairing link on demand.

## Windows clients

The bridge listens on Windows loopback at port 8080. It accepts the local client API keys and forwards model listing and completions through the authenticated tunnel. A WebSocket carries streaming responses because Cloudflare Quick Tunnel does not support direct SSE. The reverse proxy removes unsupported grammar keywords from tool parameter schemas while retaining actual field names, required fields, and tool data.

OpenCode uses the custom provider `colab-muse` with the model ID `muse-glimmer-1.5`, a 65,536-token context limit, and an 8,192-token output limit. The inference server enforces the context available on the active GPU. DeepSeek Harness uses the reported runtime context and listens on Windows loopback port 3000.

## Shutdown

The quota bar reads the account balance and active session count from the official Colab CLI. It refreshes on launch, when Muse comes online, after OFF, and on demand.

**OFF** ends all active Colab sessions on the authenticated account. The application asks the identified Muse notebook to call `google.colab.runtime.unassign()`, closes the loopback bridge and any Harness process it started, uses session-specific CLI stops for lingering assignments, and verifies zero sessions. Closing the launcher window or recovering from an error limits cleanup to the Muse session it identified. A failed cleanup retains the state for a retry.

## Source layout

- `colab/Muse_Glimmer_Colab.ipynb` contains the standalone notebook.
- `workspace/muse_colab_launcher.py` contains the Windows interface.
- `workspace/muse_colab.py` handles Firefox and T3 Code handoff, quota, discovery, and shutdown.
- `workspace/muse_transport.py` contains the OpenCode and Harness bridge.
- `workspace/muse_dsh.py` provisions the optional Harness client.
