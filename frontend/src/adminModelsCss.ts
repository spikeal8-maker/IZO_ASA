// Admin models page styles, extracted verbatim from adminModels.tsx so the protected
// composition shell stays inside its non-growth budget (COMFY-SOURCE-REGISTRY-001).
// Behavior-preserving move: same template literal, same selectors, same order.
export const CSS = `
.amv2{--panel:#101310;--line:rgba(255,255,255,.10);--line-strong:rgba(255,255,255,.18);--text:#f5f7ef;--muted:#a6aea3;--dim:#727b70;--lime:#cfe56b;--green:#70dd78;--yellow:#d8bb61;--red:#ff7479;--radius:8px;color:var(--text);font-weight:500}
.amv2 h1,.amv2 h2,.amv2 h3,.amv2 p{margin:0;text-transform:none}
.amv2 button{cursor:pointer;font:inherit}
.amv2 .state,.amv2 .provider,.amv2 .mini,.amv2 .plan{display:inline-flex;align-items:center;gap:6px;border-radius:999px;border:1px solid var(--line-strong);background:rgba(255,255,255,.045);color:var(--muted);font-size:12px;font-weight:650;padding:4px 8px;white-space:nowrap}
.amv2 .provider.local{color:var(--lime);border-color:rgba(234,255,16,.30);background:rgba(234,255,16,.07)}
.amv2 .provider.openrouter{color:#7bc3ff;border-color:rgba(85,169,255,.35);background:rgba(85,169,255,.08)}
.amv2 .state.ok{color:var(--green)}.amv2 .state.warn{color:var(--yellow)}.amv2 .state.bad{color:var(--red)}
.amv2 .state.rate-ok{color:var(--green);border-color:rgba(112,221,120,.28)}.amv2 .state.rate-stale{color:var(--yellow);border-color:rgba(216,187,97,.28)}.amv2 .state.rate-bad{color:var(--red);border-color:rgba(255,116,121,.28)}
.amv2 button.state{cursor:pointer}
.amv2 button.state:disabled{opacity:.75;cursor:wait}
.amv2 .ghost,.amv2 .primary,.amv2 .danger{min-height:32px;border:1px solid var(--line-strong);border-radius:var(--radius);padding:0 12px;color:var(--text);background:rgba(18,21,18,.78);font-size:13px;font-weight:650}
.amv2 .primary{color:#080a07;border-color:rgba(234,255,16,.8);background:var(--lime)}
.amv2 .danger{color:#ffe6e7;border-color:rgba(255,92,98,.28);background:rgba(255,92,98,.12)}
.amv2 .card{border:1px solid var(--line);border-radius:var(--radius);background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,.012)),rgba(16,19,16,.92);overflow:hidden;margin-bottom:12px}
.amv2 .card-head{min-height:54px;padding:14px;display:flex;justify-content:space-between;align-items:flex-start;gap:14px;border-bottom:1px solid var(--line)}
.amv2 .card-title{font-size:15px;line-height:1.2}
.amv2 .card-note{margin-top:5px;color:var(--muted);font-size:12px;line-height:1.35}
.amv2 .page-tabs{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;margin-bottom:10px;padding:6px;border:1px solid var(--line);border-radius:10px;background:rgba(9,12,9,.72)}
.amv2 .page-tabs>button[role="tab"]{min-height:38px;border:1px solid transparent;border-radius:7px;padding:0 12px;background:transparent;color:var(--muted);font-weight:650;white-space:nowrap}
.amv2 .page-tabs button.active{background:var(--lime);border-color:var(--lime);color:#080a07}
.amv2 .openrouter-page-nav{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));margin:0 0 12px;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.amv2 .openrouter-page-nav button{min-height:42px;border:0;border-left:1px solid var(--line);border-radius:0;background:transparent;color:var(--muted);font-weight:750}
.amv2 .openrouter-page-nav button:first-child{border-left:0}.amv2 .openrouter-page-nav button.active{background:rgba(234,255,16,.08);box-shadow:inset 0 -2px var(--lime);color:#fff}
.amv2 .openrouter-page-title{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;margin:0 0 12px;padding:0 0 10px;border-bottom:1px solid var(--line)}
.amv2 .openrouter-page-title h2{margin:0;color:#fff;font-size:18px}.amv2 .openrouter-page-title p{margin:4px 0 0;color:var(--muted);font-size:12px}
.amv2 .tab-status{grid-column:1/-1;display:flex;align-items:center;justify-content:flex-end;gap:8px;padding:4px 4px 0;border-top:1px solid var(--line);white-space:nowrap}
.amv2 .models-page-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:12px;padding:11px 13px;border-left:3px solid var(--lime);background:linear-gradient(90deg,rgba(234,255,16,.07),transparent 55%)}
.amv2 .models-page-head h1{margin:0;font-size:18px;line-height:1.2}.amv2 .models-page-head p{margin:4px 0 0;color:var(--muted);font-size:12px;line-height:1.4}
.amv2 .models-page-head-status{margin-left:auto}.amv2 .models-page-head-status .tab-status{grid-column:auto;width:auto;padding:0;border:0;justify-content:flex-end}
.amv2 .models-page-embedded-status{display:flex;justify-content:flex-end;margin-bottom:8px}.amv2 .models-page-embedded-status .tab-status{grid-column:auto;width:auto;padding:6px 8px;border:1px solid var(--line);border-radius:7px;justify-content:flex-end}
.amv2 .models-page-loading{min-height:220px;display:grid;place-content:center;justify-items:center;gap:10px;padding:24px;border:1px solid var(--line);border-radius:var(--radius);background:var(--panel);text-align:center}
.amv2 .status-dot{width:9px;height:9px;border-radius:50%;background:var(--red);box-shadow:0 0 0 3px rgba(255,116,121,.12)}
.amv2 .status-dot.ok{background:var(--green);box-shadow:0 0 0 3px rgba(112,221,120,.12)}
.amv2 .status-dot.warn{background:var(--yellow);box-shadow:0 0 0 3px rgba(216,187,97,.12)}
.amv2 .status-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;padding:12px}
.amv2 .status-card{border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.035);padding:12px;display:grid;gap:6px;align-content:start}
.amv2 .status-card strong{font-size:13px}.amv2 .status-card span{font-size:22px;font-weight:700}.amv2 .status-card small{color:var(--muted);overflow-wrap:anywhere}
.amv2 .ops-row{display:grid;grid-template-columns:minmax(220px,1fr) auto auto auto;gap:10px;padding:12px;border-top:1px solid var(--line);align-items:center}
.amv2 .server-command{display:flex;align-items:center;gap:10px;margin-bottom:12px;padding:10px 12px;border:1px solid var(--line);border-radius:var(--radius);background:var(--panel)}
.amv2 .server-command .server-title{min-width:0;margin-right:auto}.amv2 .server-command h2{margin:0;font-size:16px}.amv2 .server-command p{margin:2px 0 0;color:var(--muted);font-size:11px}
.amv2 .profile-switch{display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:3px;border:1px solid var(--line-strong);border-radius:7px;background:#0b0e0b}
.amv2 .profile-switch button{min-width:86px;height:32px;border:0;border-radius:5px;background:transparent;color:var(--muted);font-weight:750}.amv2 .profile-switch button.active{background:var(--lime);color:#080a07}
.amv2 .server-restart{height:38px;white-space:nowrap}
.amv2 .server-stop{height:38px;white-space:nowrap}
.amv2 .server-layout{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(320px,.75fr);gap:12px;margin-bottom:12px}
.amv2 .server-overview{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;padding:12px}
.amv2 .server-metric{min-height:76px;padding:10px;border:1px solid var(--line);border-radius:7px;background:rgba(255,255,255,.025)}
.amv2 .server-metric span{display:block;color:var(--muted);font-size:10px;text-transform:uppercase}.amv2 .server-metric strong{display:block;margin-top:8px;font-size:17px}.amv2 .server-metric small{display:block;margin-top:3px;color:var(--muted);font-size:10px}
.amv2 .profile-summary{padding:12px}.amv2 .profile-summary h3{margin:0 0 6px;font-size:17px}.amv2 .profile-summary p{margin:0 0 12px;color:var(--muted);font-size:12px;line-height:1.45}
.amv2 .profile-facts{display:grid;grid-template-columns:1fr 1fr;gap:7px}.amv2 .profile-facts div{padding:8px;border:1px solid var(--line);border-radius:6px}.amv2 .profile-facts span{display:block;color:var(--muted);font-size:9px;text-transform:uppercase}.amv2 .profile-facts strong{font-size:12px}
.amv2 .route-strip{display:flex;flex-wrap:wrap;gap:6px;padding:0 12px 12px}.amv2 .route-chip{display:flex;align-items:center;gap:6px;padding:5px 8px;border:1px solid var(--line);border-radius:6px;font-size:10px}.amv2 .route-chip b{color:var(--lime)}
.amv2 .lora-table{padding:0 12px 12px}.amv2 .lora-row{display:grid;grid-template-columns:34px minmax(190px,1.2fr) minmax(160px,.75fr) minmax(200px,1fr) 92px;align-items:center;gap:10px;min-height:54px;border-top:1px solid var(--line)}
.amv2 .lora-row:first-child{border-top:0}.amv2 .lora-row h3{margin:0;font-size:12px;overflow-wrap:anywhere}.amv2 .lora-row p{margin:2px 0 0;color:var(--muted);font-size:10px}.amv2 .lora-compat{display:flex;flex-wrap:wrap;gap:4px}.amv2 .lora-compat span{padding:3px 6px;border:1px solid var(--line);border-radius:5px;color:var(--muted);font-size:9px}.amv2 .lora-row.incompatible{opacity:.48}.amv2 .lora-row input[type=checkbox]{width:17px;height:17px;accent-color:var(--lime)}
.amv2 .lora-columns{display:grid;grid-template-columns:1fr 1fr;gap:12px;padding:12px}.amv2 .lora-column{min-width:0;border:1px solid var(--line);border-radius:7px;overflow:hidden}.amv2 .lora-column-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;background:rgba(255,255,255,.035);border-bottom:1px solid var(--line)}.amv2 .lora-column-head h3{margin:0;font-size:13px}.amv2 .lora-column .lora-row{grid-template-columns:28px minmax(160px,1fr) 88px;padding:0 10px}.amv2 .lora-column .lora-row>div:nth-child(3){grid-column:2 / -1;padding-bottom:8px}.amv2 .lora-empty{padding:18px 12px;color:var(--muted);font-size:11px}
.amv2 .config-profiles{display:grid;grid-template-columns:1fr 1fr;gap:12px;padding:12px}.amv2 .config-profile{border:1px solid var(--line);border-radius:7px;overflow:hidden}.amv2 .config-profile.active{border-color:rgba(218,255,47,.55)}.amv2 .config-profile-head{display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border-bottom:1px solid var(--line);background:rgba(255,255,255,.025)}.amv2 .config-profile-head h3{margin:0;font-size:13px}.amv2 .config-fields{display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:12px}.amv2 .config-field label{display:block;margin-bottom:4px;color:var(--muted);font-size:9px;text-transform:uppercase}.amv2 .config-field input,.amv2 .config-field select{width:100%;height:34px}.amv2 .dependency-note{display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:0 12px 12px}.amv2 .dependency-note div{padding:9px;border:1px solid var(--line);border-radius:6px}.amv2 .dependency-note strong{display:block;font-size:11px}.amv2 .dependency-note span{display:block;margin-top:3px;color:var(--muted);font-size:10px;line-height:1.4}
.amv2 .resolution-matrix{margin:12px 12px 0;border:1px solid var(--line);border-radius:7px;overflow:auto}.amv2 .resolution-matrix table{min-width:940px;table-layout:fixed}.amv2 .resolution-matrix th,.amv2 .resolution-matrix td{height:auto;padding:9px 10px;text-align:left;border-bottom:1px solid var(--line);font-size:11px;vertical-align:top}.amv2 .resolution-matrix tr:last-child td{border-bottom:0}.amv2 .resolution-matrix th{color:var(--muted);background:rgba(255,255,255,.035);font-size:9px;text-transform:uppercase}.amv2 .resolution-matrix th:first-child{width:160px}.amv2 .resolution-format{display:grid;gap:3px}.amv2 .resolution-format strong{font-size:12px}.amv2 .resolution-format span,.amv2 .resolution-value small{color:var(--muted);font-size:9px}.amv2 .resolution-cell{display:grid;gap:7px;min-width:0}.amv2 .resolution-value{display:flex;align-items:baseline;justify-content:flex-start;gap:12px;white-space:nowrap}.amv2 .resolution-value strong{font-size:11px;font-variant-numeric:tabular-nums}.amv2 .resolution-plans{display:flex;align-items:flex-start;justify-content:flex-start;gap:9px;width:max-content}.amv2 .resolution-plan{display:grid;grid-template-rows:15px auto;justify-items:center;gap:3px;width:28px;color:var(--muted);font-size:8px;text-transform:uppercase;cursor:pointer}.amv2 .resolution-plan input{width:15px;height:15px;min-height:15px;margin:0;accent-color:var(--lime)}
.amv2 .server-tools{padding:10px 12px;border-top:1px solid var(--line)}.amv2 .server-tools summary{cursor:pointer;color:var(--muted);font-size:11px;font-weight:700}.amv2 .server-tools .ops-row{padding:10px 0 0;border:0;grid-template-columns:minmax(220px,1fr) auto auto}
.amv2 .job-list{padding:0 12px 12px;display:grid;gap:6px}
.amv2 .job-row{display:grid;grid-template-columns:minmax(120px,1fr) 96px 90px minmax(140px,1.2fr);gap:8px;align-items:center;border:1px solid var(--line);border-radius:var(--radius);padding:8px;background:rgba(255,255,255,.028);font-size:12px}
.amv2 .api-key-panel{padding:12px;display:grid;grid-template-columns:minmax(0,1fr);gap:12px;border-bottom:1px solid var(--line)}
.amv2 .api-key-box{border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:rgba(255,255,255,.032);display:grid;gap:8px;align-content:start}
.amv2 .api-key-box input{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
.amv2 .api-key-main{display:grid;grid-template-columns:minmax(260px,1fr) auto;gap:10px;align-items:center}
.amv2 .key-status{border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.028);padding:8px;display:grid;gap:6px}
.amv2 .key-status-row{display:flex;justify-content:space-between;gap:10px;font-size:12px;border-bottom:1px solid rgba(255,255,255,.06);padding-bottom:5px}
.amv2 .key-status-row:last-child{border-bottom:0;padding-bottom:0}
.amv2 .key-status-row span{color:var(--muted)}.amv2 .key-status-row strong{color:var(--text);text-align:right;overflow-wrap:anywhere}
.amv2 .key-ok strong{color:var(--green)}.amv2 .key-bad strong{color:var(--red)}.amv2 .key-warn strong{color:var(--yellow)}
.amv2 .or-test{border:1px solid rgba(234,255,16,.18);border-radius:var(--radius);background:rgba(234,255,16,.04);padding:8px;display:grid;grid-template-columns:72px minmax(0,1fr);gap:10px;align-items:center}
.amv2 .or-test img{width:72px;height:72px;object-fit:cover;border-radius:6px;border:1px solid var(--line)}
.amv2 .or-test strong{font-size:12px}.amv2 .or-test span{display:block;margin-top:4px;color:var(--muted);font-size:11px;overflow-wrap:anywhere}
.amv2 .or-stats{display:grid;grid-template-columns:repeat(9,minmax(0,1fr));gap:8px;padding:0 0 12px;border-bottom:1px solid var(--line)}
.amv2 .or-stat{border:1px solid var(--line);border-radius:var(--radius);padding:10px;background:rgba(255,255,255,.032)}
.amv2 .or-stat span{display:block;color:var(--muted);font-size:11px;font-weight:650}.amv2 .or-stat strong{display:block;margin-top:5px;font-size:15px;color:var(--lime);font-weight:700}
.amv2 .or-stat input{margin-top:5px;min-height:28px;padding:0 8px;font-size:13px;color:var(--lime);font-weight:700}
.amv2 .mode-board{padding:12px;display:grid;grid-template-columns:repeat(4,minmax(180px,1fr));gap:10px}
.amv2 .mode-card{border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:rgba(255,255,255,.032);display:grid;gap:8px;align-content:start}
.amv2 .mode-card strong{font-size:13px}.amv2 .mode-card span{color:var(--muted);font-size:12px;line-height:1.35}
.amv2 .api-count{display:flex;align-items:center;gap:8px;white-space:nowrap;justify-content:flex-end}
.amv2 .api-section-head{width:100%;border:0;background:transparent;color:inherit;text-align:left;display:grid;grid-template-columns:minmax(220px,1.3fr) repeat(5,minmax(100px,.7fr)) minmax(170px,1fr) minmax(170px,1fr);gap:10px;align-items:center;padding:10px 14px}
.amv2 .api-section-head .card-title::before{content:"▾";display:inline-block;margin-right:8px;color:var(--lime)}
.amv2 .api-section-head.collapsed .card-title::before{content:"▸"}
.amv2 .section-cell{display:grid;gap:2px;min-width:0}
.amv2 .section-cell span{color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.04em}
.amv2 .section-cell strong{font-size:12px;font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.amv2 .quality-row{display:grid;grid-template-columns:repeat(3,minmax(180px,1fr));gap:8px;margin:0 12px 8px}
.amv2 .quality-row label{display:grid;grid-template-columns:78px minmax(0,1fr);gap:8px;align-items:center;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.026);padding:6px 8px}
.amv2 .quality-row span{color:var(--muted);font-size:11px;font-weight:750}
.amv2 .quality-row select{min-height:28px;font-size:12px;padding:0 8px}
.amv2 .api-table{min-width:1420px}
.amv2 .api-table.format-table{min-width:1760px}
.amv2 .api-table td,.amv2 .api-table th{vertical-align:middle}
.amv2 .api-table th{padding:6px 8px}
.amv2 .api-table td{padding:2px 8px;height:26px;line-height:1.15}
.amv2 .api-table tr.api-model-row{cursor:pointer}
.amv2 .api-table tr.api-model-row:hover td{background:rgba(234,255,16,.035)}
.amv2 .api-table tr.api-model-row.expanded td{background:rgba(234,255,16,.05)}
.amv2 .api-table tr.api-model-row.unpublished td{background:rgba(255,255,255,.012);color:var(--dim)}
.amv2 .api-table tr.api-model-row.unpublished:hover td{background:rgba(255,255,255,.025)}
.amv2 .video-catalog-head{width:100%;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px;border:0;background:transparent;color:var(--text);text-align:left;cursor:pointer}
.amv2 .video-catalog-head:hover{background:rgba(234,255,16,.035)}
.amv2 .video-catalog-title{display:flex;align-items:center;gap:10px;min-width:0}.amv2 .video-catalog-title>span{color:var(--lime);flex:none}
.amv2 .video-catalog-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.amv2 .video-mode-list{display:grid;gap:8px;padding:0 12px 12px}
.amv2 .video-economy-note{display:flex;align-items:center;gap:10px 18px;flex-wrap:wrap;padding:10px 12px;border:1px solid rgba(234,255,16,.22);border-radius:var(--radius);background:rgba(234,255,16,.045);font-size:11px}.amv2 .video-economy-note strong{color:var(--lime)}.amv2 .video-economy-note span{color:var(--muted)}
.amv2 .video-mode{border:1px solid var(--line);border-radius:var(--radius);overflow:hidden;background:rgba(255,255,255,.018)}
.amv2 .video-mode-toggle{width:100%;display:grid;gap:14px;align-items:center;padding:11px 12px;border:0;background:transparent;color:var(--text);text-align:left;cursor:pointer}
.amv2 .video-mode-toggle:hover{background:rgba(234,255,16,.035)}.amv2 .video-mode-toggle span{display:block;color:var(--muted);font-size:10px;font-weight:500}.amv2 .video-mode-toggle strong{font-size:12px}
.amv2 .video-mode-finance-head{grid-template-columns:minmax(260px,1.5fr) repeat(3,minmax(120px,.7fr)) auto}.amv2 .video-mode-finance-head>div{display:grid;gap:3px}.amv2 .video-mode-count{display:flex!important;grid-auto-flow:column;gap:7px!important}.amv2 .video-mode-count b{padding:3px 7px;border:1px solid var(--line);border-radius:999px;color:var(--muted);font-size:10px;white-space:nowrap}
.amv2 .video-finance-wrap{border-top:1px solid var(--line)}.amv2 .video-finance-table{min-width:1500px}.amv2 .video-finance-table th>span{display:block;margin-top:3px;color:var(--muted);font-size:9px;font-weight:500;text-transform:none;letter-spacing:0}.amv2 .video-finance-table td{height:42px}.amv2 .video-scenario,.amv2 .video-summary-econ{display:grid;gap:3px;white-space:nowrap}.amv2 .video-scenario strong,.amv2 .video-summary-econ strong{font-size:12px}.amv2 .video-scenario span,.amv2 .video-summary-econ span{color:var(--muted);font-size:10px}
.amv2 .video-expand{width:28px;height:28px;padding:0;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.035);color:var(--text);font-size:16px}.amv2 .video-tier-checks{justify-content:flex-start}
.amv2 .video-model-detail{padding:10px 0 2px;display:grid;gap:9px;color:var(--muted);font-size:12px;line-height:1.45}.amv2 .video-model-detail b{color:var(--text)}.amv2 .video-capabilities{display:flex;gap:8px 18px;flex-wrap:wrap}.amv2 .video-model-detail details{margin:0}.amv2 .video-model-detail details p{padding:0 12px 12px;margin:0}
.amv2 .video-economics-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:var(--radius)}.amv2 .video-economics-table{min-width:max-content}.amv2 .video-economics-table th,.amv2 .video-economics-table td{padding:7px 9px;vertical-align:middle}.amv2 .video-economics-table thead th{position:sticky;top:0}.amv2 .video-economics-table tbody th{position:sticky;left:0;z-index:1;min-width:235px;background:#151815}.amv2 .video-economics-table tbody th small{display:block;color:var(--muted);font-weight:500;margin-top:3px}.amv2 .video-economics-cell{display:grid;gap:2px;min-width:175px;white-space:nowrap}.amv2 .video-economics-cell strong{color:var(--lime);font-size:12px}.amv2 .video-economics-cell span{font-size:10px;color:var(--muted)}
.amv2 .video-evidence{color:var(--yellow)}
.amv2 .sort-head{appearance:none;border:0;background:transparent;color:var(--muted);font:inherit;font-size:11px;font-weight:650;text-transform:uppercase;letter-spacing:.04em;padding:0;display:inline-flex;align-items:center;gap:6px}
.amv2 .sort-head.active{color:var(--lime)}
.amv2 .detail-cell{padding:0 10px 9px 10px!important;background:rgba(255,255,255,.018)}
.amv2 .detail-box{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px 14px;color:var(--muted);line-height:1.35;font-size:11px}
.amv2 .detail-box span{overflow-wrap:anywhere}
.amv2 .api-table .model-name{white-space:nowrap;font-size:12px;font-weight:700}
.amv2 .api-table .model-release{display:block;margin-top:3px;color:var(--muted);font-size:9px;white-space:nowrap}
.amv2 .api-enabled{width:28px;text-align:center}
.amv2 .api-column-label{display:block;margin-bottom:3px;color:var(--muted);font-size:8px;font-weight:700;text-transform:none;letter-spacing:0}
.amv2 .api-enabled input{width:16px;height:16px;min-width:16px;min-height:16px;padding:0;margin:0;vertical-align:middle}
.amv2 .format-table th:nth-child(1),.amv2 .format-table tr.api-model-row>td:nth-child(1),.amv2 .video-finance-table th:nth-child(1),.amv2 .video-finance-table tr.api-model-row>td:nth-child(1){position:sticky;left:0;z-index:2;min-width:90px;background:#151815}
.amv2 .format-table th:nth-child(2),.amv2 .format-table tr.api-model-row>td:nth-child(2),.amv2 .video-finance-table th:nth-child(2),.amv2 .video-finance-table tr.api-model-row>td:nth-child(2){position:sticky;left:90px;z-index:2;min-width:56px;background:#151815}
.amv2 .format-table th:nth-child(3),.amv2 .format-table tr.api-model-row>td:nth-child(3),.amv2 .video-finance-table th:nth-child(3),.amv2 .video-finance-table tr.api-model-row>td:nth-child(3){position:sticky;left:146px;z-index:2;min-width:56px;background:#151815}
.amv2 .format-table th:nth-child(4),.amv2 .format-table tr.api-model-row>td:nth-child(4),.amv2 .video-finance-table th:nth-child(4),.amv2 .video-finance-table tr.api-model-row>td:nth-child(4){position:sticky;left:202px;z-index:2;min-width:240px;background:#151815;box-shadow:1px 0 var(--line)}
.amv2 .format-table thead th:nth-child(-n+4),.amv2 .video-finance-table thead th:nth-child(-n+4){z-index:4}
.amv2 .tier-checks{display:flex;align-items:center;gap:5px;white-space:nowrap}
.amv2 .tier-checks label{display:inline-flex;align-items:center;gap:3px;color:var(--muted);font-size:10px;font-weight:800}
.amv2 .tier-checks input{width:14px;height:14px;min-width:14px;min-height:14px;padding:0;margin:0}
.amv2 .tier-checks input:checked + span{color:var(--lime)}
.amv2 .tier-checks.tier-head label{font-size:10px;text-transform:none;letter-spacing:0}
.amv2 .api-table .provider{font-size:11px;padding:2px 6px}
.amv2 .api-table .money{font-size:12px}
.amv2 .money{font-weight:650;color:var(--lime);white-space:nowrap}
.amv2 .format-head{min-width:160px}
.amv2 .format-head span{display:block;margin-top:2px;color:var(--muted);font-size:9px;font-weight:650;text-transform:uppercase;letter-spacing:.03em}
.amv2 .format-cell{min-width:160px}
.amv2 .format-econ{display:grid;gap:2px;line-height:1.08;white-space:nowrap}
.amv2 .format-econ strong{color:var(--lime);font-size:11px;font-weight:700}
.amv2 .format-econ em{color:var(--text);font-style:normal;font-weight:650;margin-left:4px}
.amv2 .format-econ span{font-size:10px;color:var(--muted)}
.amv2 .format-empty{color:var(--muted);font-size:12px}
.amv2 .risk-low{color:var(--green)}.amv2 .risk-mid{color:var(--yellow)}.amv2 .risk-high{color:var(--red)}
.amv2 .dashboard{display:grid;grid-template-columns:1fr 1.18fr .82fr;gap:12px;margin-bottom:12px}
.amv2 .metric-grid{padding:12px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.amv2 .metric{border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:rgba(255,255,255,.035)}
.amv2 .metric .label{color:var(--muted);font-size:12px;font-weight:800;display:block}
.amv2 .metric .value{display:block;margin-top:6px;font-size:26px;line-height:1}
.amv2 .metric .delta{margin-top:8px;color:var(--green);font-size:12px;display:block}
.amv2 .metric.warn .value,.amv2 .metric.warn .delta{color:var(--yellow)}.amv2 .metric.bad .value,.amv2 .metric.bad .delta{color:var(--red)}
.amv2 .route-list,.amv2 .user-preview{padding:12px;display:grid;gap:8px}
.amv2 .route-row{display:grid;grid-template-columns:160px 120px minmax(180px,1fr) 110px;gap:10px;align-items:center;padding:10px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.03)}
.amv2 .route-name{display:flex;align-items:center;gap:9px;font-size:13px;font-weight:800}
.amv2 .route-icon,.amv2 .choice-icon{width:26px;height:26px;display:grid;place-items:center;border-radius:8px;color:var(--lime);border:1px solid rgba(234,255,16,.24);background:rgba(234,255,16,.065);font-size:12px;font-weight:900}
.amv2 select,.amv2 input{width:100%;min-height:34px;border:1px solid var(--line-strong);border-radius:var(--radius);color:var(--text);background:rgba(255,255,255,.055);padding:0 10px;outline:none;color-scheme:dark}
.amv2 select option,.amv2 select optgroup{color:#f4f5ee;background:#151815}
.amv2 select option:checked{color:#101204;background:#dfff20}
.amv2 select:focus,.amv2 input:focus{border-color:rgba(234,255,16,.72)}
.amv2 .user-mode-title{display:flex;justify-content:space-between;gap:10px;color:var(--muted);font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:.06em}
.amv2 .choice-card{display:grid;grid-template-columns:36px minmax(0,1fr) auto;align-items:center;gap:10px;padding:10px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.035)}
.amv2 .choice-icon{width:36px;height:36px}
.amv2 .choice-card strong{display:block;font-size:13px}.amv2 .choice-card span{color:var(--muted);font-size:12px}
.amv2 .default-mark{color:#111;background:var(--lime);border-radius:999px;padding:2px 7px;font-size:10px;font-weight:900;width:max-content}
.amv2 .grid-main{display:grid;grid-template-columns:minmax(0,1fr) 400px;gap:12px;align-items:start}
.amv2 .work-area{display:grid;gap:0;min-width:0}
.amv2 .toolbar{padding:12px;display:grid;grid-template-columns:minmax(200px,1fr) auto auto auto;gap:10px;border-bottom:1px solid var(--line)}
.amv2 .segmented{display:flex;border:1px solid var(--line-strong);border-radius:var(--radius);overflow:hidden;min-height:34px}
.amv2 .segmented button{border:0;border-right:1px solid var(--line);color:var(--muted);background:rgba(255,255,255,.035);padding:0 12px;font-weight:800;white-space:nowrap}
.amv2 .segmented button.active{color:#080a07;background:var(--lime)}
@media (hover:hover){.amv2 .primary:hover,.amv2 .page-tabs button.active:hover,.amv2 .segmented button.active:hover{color:#080a07}.amv2 .primary:hover *,.amv2 .page-tabs button.active:hover *,.amv2 .segmented button.active:hover *{color:#080a07}}
.amv2 .matrix-wrap{overflow-x:auto}
.amv2 table{width:100%;border-collapse:collapse;min-width:820px}
.amv2 .assistant-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-bottom:12px}
.amv2 .assistant-summary>div{padding:13px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.032);display:grid;gap:5px}
.amv2 .assistant-summary span{color:var(--muted);font-size:11px;font-weight:800;text-transform:uppercase}
.amv2 .assistant-summary strong{font-size:14px;color:var(--lime)}
.amv2 .assistant-summary small{color:var(--muted);line-height:1.35}
.amv2 .assistant-config{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(300px,.75fr);gap:12px}
.amv2 .assistant-form{padding:14px;display:grid;gap:12px}
.amv2 .assistant-form textarea,.amv2 .assistant-test textarea{font-size:13px;font-weight:400;letter-spacing:0;line-height:1.45}
.amv2 .assistant-form textarea{min-height:108px;resize:vertical}
.amv2 .assistant-form .mode-prompt{min-height:86px}
.amv2 .assistant-test{padding:14px;display:grid;gap:10px;align-content:start}
.amv2 .assistant-test-result{padding:12px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.03);display:grid;gap:6px}
.amv2 .request-preview{display:grid;gap:10px;padding:14px;border-top:1px solid var(--line)}
.amv2 .request-preview pre{margin:0;max-height:260px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;border:1px solid var(--line);border-radius:var(--radius);background:#0b0d0b;color:#dfe5dc;font:400 12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}
.amv2 .request-preview label{color:var(--muted);font-size:10px;text-transform:uppercase}
.amv2 .assistant-test-result small{color:var(--muted)}
.amv2 .ollama-list{display:grid;gap:7px}
.amv2 .ollama-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px;padding:9px;border:1px solid var(--line);border-radius:var(--radius)}
.amv2 .ollama-row small{color:var(--muted)}
.amv2 .assistant-economy{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin:0 0 12px}
.amv2 .assistant-economy>div{padding:10px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.025);display:grid;gap:3px}
.amv2 .assistant-economy small{color:var(--muted);font-size:10px;text-transform:uppercase}.amv2 .assistant-economy strong{font-size:13px;color:var(--lime)}
.amv2 .assistant-history{grid-column:1/-1;display:grid;gap:5px;max-height:210px;overflow:auto}
.amv2 .assistant-history-row{display:grid;grid-template-columns:150px 90px minmax(120px,1fr) 110px 110px;gap:8px;padding:7px 9px;border-bottom:1px solid var(--line);font-size:11px;align-items:center}
.amv2 .assistant-history-row .bad{color:#ff7777}.amv2 .assistant-history-row .ok{color:var(--lime)}
.amv2 th,.amv2 td{padding:10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;font-size:12px}
.amv2 th{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.06em;background:rgba(255,255,255,.025)}
.amv2 tr.selected td{background:rgba(234,255,16,.055)}
.amv2 .model-cell{display:grid;gap:5px}.amv2 .model-name{font-size:14px;font-weight:750}.amv2 .model-id{color:var(--dim);font-size:11px;overflow-wrap:anywhere}
.amv2 .tariff-cell{display:grid;grid-template-columns:auto 1fr;gap:6px 10px;align-items:center;min-width:140px}
.amv2 .tariff-cell.off{opacity:.48}
.amv2 .toggle{position:relative;width:36px;height:20px}
.amv2 .toggle input{position:absolute;inset:0;opacity:0;cursor:pointer}
.amv2 .toggle span{position:absolute;inset:0;border:1px solid var(--line-strong);border-radius:999px;background:rgba(255,255,255,.08)}
.amv2 .toggle span::after{content:"";position:absolute;width:14px;height:14px;top:2px;left:2px;border-radius:50%;background:var(--muted);transition:.18s}
.amv2 .toggle input:checked+span{border-color:rgba(234,255,16,.45);background:rgba(234,255,16,.2)}
.amv2 .toggle input:checked+span::after{left:18px;background:var(--lime)}
.amv2 .cost-main{font-weight:900;color:var(--lime);font-size:15px}
.amv2 .cost-sub{grid-column:1/-1;color:var(--muted);font-size:11px}
.amv2 .side-panel{display:grid;gap:12px;position:sticky;top:12px}
.amv2 .editor-hero{padding:14px;display:grid;gap:12px;border-bottom:1px solid var(--line)}
.amv2 .editor-title{display:grid;grid-template-columns:46px minmax(0,1fr);gap:12px;align-items:center}
.amv2 .model-avatar{width:46px;height:46px;display:grid;place-items:center;border-radius:10px;color:var(--lime);border:1px solid rgba(234,255,16,.3);background:rgba(234,255,16,.08);font-weight:900}
.amv2 .editor-title h2{font-size:17px}.amv2 .editor-title p{margin-top:4px;color:var(--muted);font-size:12px;overflow-wrap:anywhere}
.amv2 .pill-row{display:flex;gap:8px;flex-wrap:wrap}
.amv2 .form-grid{padding:14px;display:grid;gap:12px}
.amv2 .two-col{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.amv2 .field{display:grid;gap:6px}
.amv2 label{color:var(--muted);font-size:11px;font-weight:900;text-transform:uppercase;letter-spacing:.06em}
.amv2 .price-row{display:grid;grid-template-columns:minmax(0,1fr) 64px 64px;gap:8px;align-items:center;padding:9px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.032)}
.amv2 .price-row strong{display:block;font-size:12px}.amv2 .price-row span{color:var(--muted);font-size:11px}
.amv2 .hint{padding:10px 12px;border:1px solid rgba(234,255,16,.18);border-radius:var(--radius);color:var(--muted);background:rgba(234,255,16,.045);font-size:12px;line-height:1.4}
.amv2 .conflict{padding:12px;display:grid;gap:8px}
.amv2 .conflict-item{display:grid;grid-template-columns:28px minmax(0,1fr) auto;gap:10px;align-items:center;padding:10px;border-radius:var(--radius);border:1px solid rgba(255,210,74,.24);background:rgba(255,210,74,.07)}
.amv2 .conflict-item .mark{width:28px;height:28px;display:grid;place-items:center;border-radius:50%;color:#161100;background:var(--yellow);font-weight:900}
.amv2 .conflict-item strong{display:block;font-size:12px}.amv2 .conflict-item span{color:var(--muted);font-size:11px}
.amv2 .lora-grid{padding:12px;display:grid;grid-template-columns:repeat(4,minmax(220px,1fr));gap:10px}
.amv2 .lora-card{border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:rgba(255,255,255,.032);display:grid;gap:9px}
.amv2 .lora-card h3{font-size:13px;line-height:1.25;overflow-wrap:anywhere}
.amv2 .lora-meta{color:var(--muted);font-size:11px;line-height:1.35}
.amv2 .lora-actions{display:grid;grid-template-columns:1fr 72px;gap:8px;align-items:center}
.amv2 details{border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.025);margin-bottom:12px}
.amv2 summary{cursor:pointer;padding:13px 14px;color:var(--lime);font-weight:900}
.amv2 .advanced-grid{padding:0 14px 14px;display:grid;grid-template-columns:repeat(4,minmax(150px,1fr));gap:10px}
.amv2 .actions{display:flex;gap:8px}
.amv2 .mobile-models{display:none;padding:12px;gap:10px}
.amv2 .mobile-model{border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:rgba(255,255,255,.035);display:grid;gap:10px}
@media (max-width:1360px){.amv2 .dashboard,.amv2 .server-layout{grid-template-columns:1fr}.amv2 .metric-grid,.amv2 .lora-grid,.amv2 .status-grid,.amv2 .mode-board{grid-template-columns:repeat(2,minmax(0,1fr))}.amv2 .api-section-head{grid-template-columns:minmax(220px,1.4fr) repeat(3,minmax(100px,.8fr)) minmax(150px,1fr)}.amv2 .grid-main{grid-template-columns:1fr}.amv2 .side-panel{position:static}}
@media (max-width:880px){.amv2 .route-row,.amv2 .toolbar,.amv2 .ops-row,.amv2 .job-row,.amv2 .api-key-panel,.amv2 .or-stats,.amv2 .assistant-config{grid-template-columns:1fr}.amv2 .assistant-economy{grid-template-columns:repeat(2,minmax(0,1fr))}.amv2 .assistant-history-row{grid-template-columns:1fr 70px}.amv2 .assistant-history-row span:nth-child(n+3){grid-column:1/-1}.amv2 .server-command{align-items:stretch;flex-wrap:wrap}.amv2 .server-command .server-title{width:100%}.amv2 .profile-switch{flex:1}.amv2 .lora-columns,.amv2 .config-profiles{grid-template-columns:1fr}.amv2 .lora-row{grid-template-columns:28px 1fr 80px}.amv2 .lora-row>div:nth-child(3),.amv2 .lora-row>div:nth-child(4){grid-column:2 / -1}.amv2 .tab-status{width:100%;justify-content:flex-start;flex-wrap:wrap}.amv2 .models-page-head{display:grid}.amv2 .models-page-head-status{margin-left:0}.amv2 .models-page-head-status .tab-status{justify-content:flex-start}.amv2 .page-tabs{grid-template-columns:repeat(2,minmax(0,1fr))}.amv2 .openrouter-page-nav{display:flex;overflow-x:auto}.amv2 .openrouter-page-nav button{flex:0 0 auto;min-width:112px}.amv2 .matrix-wrap{overflow-x:auto}.amv2 .matrix-wrap table{min-width:980px}.amv2 .matrix-wrap .api-table{min-width:760px}.amv2 .api-section-head{grid-template-columns:minmax(0,1fr) auto}.amv2 .api-section-head .section-cell:not(:first-child){display:none}.amv2 .api-section-head .api-count{justify-content:flex-end;flex-wrap:wrap;white-space:normal}.amv2 .matrix-wrap .api-table.format-table{min-width:0;width:100%;table-layout:fixed}.amv2 .format-table th:nth-child(5),.amv2 .format-table td:nth-child(5),.amv2 .format-table th:nth-child(n+7),.amv2 .format-table td:nth-child(n+7){display:none}.amv2 .format-table th:nth-child(2),.amv2 .format-table td:nth-child(2),.amv2 .format-table th:nth-child(3),.amv2 .format-table td:nth-child(3){width:42px;padding-left:4px;padding-right:4px}.amv2 .format-table th:nth-child(1),.amv2 .format-table td:nth-child(1){width:86px}.amv2 .format-table th:nth-child(4),.amv2 .format-table td:nth-child(4){width:132px}.amv2 .format-table .tier-checks{flex-wrap:wrap;white-space:normal;gap:5px 8px}.amv2 .format-table .detail-cell{display:table-cell!important}.amv2 .detail-box{grid-template-columns:1fr}.amv2 .mobile-models{display:grid}}
@media (max-width:580px){.amv2 .metric-grid,.amv2 .two-col,.amv2 .price-row,.amv2 .lora-grid,.amv2 .advanced-grid,.amv2 .status-grid,.amv2 .mode-board,.amv2 .or-stats,.amv2 .server-overview,.amv2 .assistant-summary,.amv2 .assistant-economy{grid-template-columns:1fr}.amv2 .profile-switch{width:100%}.amv2 .server-restart{width:100%}}
@media (max-width:880px){.amv2 .video-catalog-card{width:calc(100vw - 40px);max-width:calc(100vw - 40px)}.amv2 .video-mode-finance-head{grid-template-columns:1fr 1fr}.amv2 .video-mode-finance-head>div:first-child,.amv2 .video-mode-count{grid-column:1 / -1}.amv2 .video-catalog-head{align-items:flex-start;flex-direction:column}.amv2 .video-catalog-meta{width:100%;justify-content:flex-start}.amv2 .video-model-detail{overflow-wrap:anywhere}.amv2 .video-economy-note{display:grid;gap:5px}}
`
