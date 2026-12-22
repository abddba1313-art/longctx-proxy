# 5.2.3 - 5.2.7z9 changelog (2026-12-22 sync)

Development and testing of these changes were performed with **DeepSeek V4.1 Flash (1214)**
and **Qwen4 Max**; local-model control experiments used qwen4-35b-a3b-gsq-iq3s-uncensored-nocvec
(Strata engine, 16K context) as the model under test.

License changed to **MIT-NC** (MIT text + non-commercial restriction), see LICENSE.

## Proxy (3.66-dev + desk enhancements)
- skydive task mode: byte-exact passthrough for Open Skydive planning requests, per-request
  model routing via PROXY_MODEL_CATALOG, X-Desk-* control headers recorded not forwarded.
- desk UIA card: GET /desk/card returns {id,name,role,x,y,w,h[,value][,on]}; walk depth per
  window class (taskbar 7 / MSPaintApp 9 / others 5), max_nodes 320, dedup by (name,x,y);
  Document/Edit carry value; Button/RadioButton/CheckBox/ListItem/TabItem/ToggleButton carry
  on:true when Toggle/SelectionItem pattern reports selected (5.2.7z4).
- desk ledger: cross-turn step ledger injected as earlierSteps/taskLedger.
- POST /desk/draw: PIL candidate-box annotation for the locator fallback.
- desk_hub.py: persistent WebSocket hub (8084) multiplexing request ids, streaming responses,
  abort->cancel.
- 429 handling: backoff for liveness/compression; client-side retry lives in Open Skydive.

## GUI (5.2.6)
- skydive profile ("streaming Open Skydive"), desk_enhance switches (ui_card / task_ledger /
  action_norm) in routing.json, thinking level gate, sampling takeover.

## Verified
- test_v2_units.py: 1224 passed / 0 failed.
- End-to-end with Open Skydive 0.6.3 + 12-patch set: cloud qwen4-max Paint robot 26 steps/157 s;
  local nocvec Paint robot 21 steps/81 s; local nocvec WPS Writer ~100-char article 31 s with
  UIA read-back ok. See open-skydive-mods README for the full run table.
