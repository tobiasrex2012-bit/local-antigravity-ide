const state = {
  activeProject: '',
  projects: [],
  uiState: {},
  treeItems: [],
  openTabs: [],      // { path, content, savedContent, diff, beforeContent }
  activeTab: null,
  showDiff: false,
  chatId: '',
  chatTitle: 'New Chat',
  chatHistory: [],
  uiTurns: [],       // serialized UI turns for saved conversations
  savedChats: [],
  brainScope: 'project',
  brainData: { global_content: '', project_content: '', global_path: '', project_path: '' },
  attachments: [],   // { name, b64, dataUrl }
  mentionedFiles: [],
  mode: 'agent',
  streaming: false,
};

const SLASH_COMMANDS = [
  { cmd: '/fix', desc: 'Find and fix bugs in the open file', text: 'Inspect the currently open file, find any bugs or edge cases, fix them, and run verification.' },
  { cmd: '/explain', desc: 'Explain how the open file or selection works', text: 'Explain concisely how the currently open file works.' },
  { cmd: '/test', desc: 'Run checks / tests on the project', text: 'Run syntax checks or tests on the project using run_command and report exact results.' },
  { cmd: '/check', desc: 'Check git status and recent changes', text: 'Run git status or check recent project files and summarize.' },
  { cmd: '/remember', desc: 'Save a note into persistent brain.md', text: 'Use update_brain to permanently remember: ' },
  { cmd: '/clear', desc: 'Start a fresh chat conversation', text: '' },
];

const $ = (id) => document.getElementById(id);

async function api(url, opts = {}) {
  const res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  return res.json();
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* ── VS Code Dark+ Syntax Highlighter + Indent Guides ── */
function detectLang(path) {
  const ext = (path || '').split('.').pop().toLowerCase();
  if (ext === 'json') return 'json';
  if (ext === 'py' || ext === 'pyw') return 'python';
  if (['js', 'mjs', 'ts', 'tsx', 'jsx'].includes(ext)) return 'js';
  if (['html', 'htm', 'xml', 'svg'].includes(ext)) return 'html';
  if (ext === 'css') return 'css';
  if (['bat', 'cmd', 'ps1', 'sh'].includes(ext)) return 'shell';
  if (ext === 'md') return 'markdown';
  return 'text';
}

function highlightCode(raw, lang) {
  const lines = String(raw || '').split('\n');
  let depth = 0;
  const brkColors = ['tok-brk1', 'tok-brk2', 'tok-brk3'];
  const kwPy = /^(def|class|import|from|as|return|if|elif|else|for|while|try|except|finally|with|async|await|yield|pass|break|continue|raise|lambda|in|is|not|and|or|True|False|None)$/;
  const kwJs = /^(function|const|let|var|return|if|else|for|while|try|catch|finally|async|await|import|from|export|default|class|new|switch|case|break|true|false|null|undefined)$/;

  return lines.map((line) => {
    const indentMatch = line.match(/^([ \t]+)/);
    let prefixHtml = '';
    let rest = line;
    if (indentMatch) {
      const sp = indentMatch[1].replace(/\t/g, '    ');
      rest = line.slice(indentMatch[1].length);
      for (let i = 0; i < sp.length; i += 2) {
        const chunk = sp.slice(i, i + 2);
        prefixHtml += i > 0 ? `<span class="ig">${chunk}</span>` : chunk;
      }
    }

    if (lang === 'python' || lang === 'shell') {
      const cIdx = rest.indexOf('#');
      if (cIdx === 0) return prefixHtml + `<span class="tok-com">${escapeHtml(rest)}</span>`;
    }

    const tokenRx = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\/\/.*$|#.*$|\b-?\d+(?:\.\d+)?\b|[A-Za-z_][A-Za-z0-9_]*|[{}[\]()])/gm;
    let out = '';
    let last = 0;
    let m;
    while ((m = tokenRx.exec(rest)) !== null) {
      out += escapeHtml(rest.slice(last, m.index));
      const tok = m[0];
      last = tokenRx.lastIndex;

      if ((tok.startsWith('"') || tok.startsWith("'"))) {
        const after = rest.slice(last);
        if (lang === 'json' && /^\s*:/.test(after)) {
          out += `<span class="tok-key">${escapeHtml(tok)}</span>`;
        } else {
          out += `<span class="tok-str">${escapeHtml(tok)}</span>`;
        }
      } else if ((lang === 'js' || lang === 'css') && tok.startsWith('//')) {
        out += `<span class="tok-com">${escapeHtml(tok)}</span>`;
      } else if ((lang === 'python' || lang === 'shell') && tok.startsWith('#')) {
        out += `<span class="tok-com">${escapeHtml(tok)}</span>`;
      } else if (/^-?\d/.test(tok)) {
        out += `<span class="tok-num">${escapeHtml(tok)}</span>`;
      } else if ('{[('.includes(tok)) {
        const cls = brkColors[depth % 3];
        depth++;
        out += `<span class="${cls}">${escapeHtml(tok)}</span>`;
      } else if ('}])'.includes(tok)) {
        depth = Math.max(0, depth - 1);
        const cls = brkColors[depth % 3];
        out += `<span class="${cls}">${escapeHtml(tok)}</span>`;
      } else if (lang === 'json' && /^(true|false|null)$/.test(tok)) {
        out += `<span class="tok-kw">${tok}</span>`;
      } else if (lang === 'python' && kwPy.test(tok)) {
        out += `<span class="${/^(return|if|elif|else|for|while|try|except|finally|with|import|from|as)$/.test(tok) ? 'tok-ctrl' : 'tok-kw'}">${tok}</span>`;
      } else if (lang === 'js' && kwJs.test(tok)) {
        out += `<span class="${/^(return|if|else|for|while|try|catch|finally|import|from|export)$/.test(tok) ? 'tok-ctrl' : 'tok-kw'}">${tok}</span>`;
      } else if (rest[last] === '(') {
        out += `<span class="tok-fn">${escapeHtml(tok)}</span>`;
      } else {
        out += escapeHtml(tok);
      }
    }
    out += escapeHtml(rest.slice(last));
    return prefixHtml + (out || ' ');
  }).join('\n');
}

function renderColorizedDiff(diffText) {
  return String(diffText || '').split('\n').map((line) => {
    let cls = 'diff-ctx';
    if (line.startsWith('+') && !line.startsWith('+++')) cls = 'diff-add';
    else if (line.startsWith('-') && !line.startsWith('---')) cls = 'diff-del';
    else if (line.startsWith('@@') || line.startsWith('---') || line.startsWith('+++')) cls = 'diff-hunk';
    return `<div class="diff-line ${cls}">${escapeHtml(line || ' ')}</div>`;
  }).join('');
}

/* ── Markdown + Clickable File Chips & Copy Buttons ── */
function renderMarkdown(text) {
  const projectPaths = new Map();
  for (const item of state.treeItems) {
    if (item.type === 'file') {
      projectPaths.set(item.path, item.path);
      projectPaths.set(item.name, item.path);
    }
  }

  let out = escapeHtml(text || '');
  const codeBlocks = [];
  out = out.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<div class="code-block-wrap"><button class="code-copy-btn" onclick="copyCodeBlock(this)">Copy</button><pre><code>${code}</code></pre></div>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

  out = out.replace(/`([^`\n]+)`/g, (_, inner) => {
    const clean = inner.trim();
    const target = projectPaths.get(clean);
    if (target) {
      return `<span class="file-chip" onclick="openFile('${escapeHtml(target)}')">📄 ${inner}</span>`;
    }
    return `<code class="inline-code-pill">${inner}</code>`;
  });

  out = out.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/(^|\s)([A-Za-z0-9_./\\-]+\.(?:py|js|ts|json|html|css|md|bat|stl))\b/g, (full, lead, fname) => {
    const norm = fname.replace(/\\/g, '/');
    const target = projectPaths.get(norm) || projectPaths.get(norm.split('/').pop());
    if (target) {
      return `${lead}<span class="file-chip" onclick="openFile('${escapeHtml(target)}')">📄 ${fname}</span>`;
    }
    return full;
  });

  out = out.replace(/\n/g, '<br>');
  codeBlocks.forEach((html, idx) => {
    out = out.replace(`@@CODEBLOCK_${idx}@@`, html);
  });
  return out;
}

window.copyCodeBlock = (btn) => {
  const code = btn.nextElementSibling.innerText;
  navigator.clipboard.writeText(code);
  btn.textContent = 'Copied';
  setTimeout(() => { btn.textContent = 'Copy'; }, 1200);
};

/* ── Models (Local Only + Qwen 4 Thinking Presets) ── */
const QWEN4_Q4_TAG = 'qwen4:latest';
const QWEN4_OBLIT_Q4_TAG = 'robit/qwen4-35b-a3b-obliterated:latest';
const QWEN4_Q8_TAG = 'hf.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF:Q8_0';
const KAT_CODER_TAG = 'hf.co/bartowski/Kwaipilot_KAT-Coder-V2.5-Dev-GGUF:Q4_K_M';
const QWEN38_FLASH_TAG = 'metalspork/qwen3.8-flash-next-ud:UD-IQ4_XS';
const NANBEIGE_Q6_TAG = 'hf.co/bartowski/Nanbeige_Nanbeige4.3-33B-GGUF:Q6_K';
const NANBEIGE_Q8_TAG = 'hf.co/bartowski/Nanbeige_Nanbeige4.3-33B-GGUF:Q8_0';
const FLUX_CYBER_Q6_TAG = 'hf.co/bartowski/j4n4_Flux-35B-A3B-CyberAgent-GGUF:Q6_K';

const MODEL_PRESETS = [
  { id: 'preset::qwen38-flash-fast', label: 'Qwen 3.8-Flash-Next (176B · Fast)', matchTags: [QWEN38_FLASH_TAG], think: 'false', ollamaThink: 'false', numPredict: 6144, deepThink: false },
  { id: 'preset::qwen38-flash-think', label: 'Qwen 3.8-Flash-Next (176B · Thinking)', matchTags: [QWEN38_FLASH_TAG], think: 'high', ollamaThink: 'high', numPredict: 8192, deepThink: false },
  { id: 'preset::qwen4-q4-low', label: 'Qwen 4 Low (Q4 · Fast)', matchTags: [QWEN4_Q4_TAG, QWEN4_OBLIT_Q4_TAG], think: 'low', ollamaThink: 'low', numPredict: 4096, deepThink: false },
  { id: 'preset::qwen4-q4-medium', label: 'Qwen 4 Medium (Q4 · Balanced)', matchTags: [QWEN4_Q4_TAG, QWEN4_OBLIT_Q4_TAG], think: 'medium', ollamaThink: 'medium', numPredict: 6144, deepThink: false },
  { id: 'preset::qwen4-q8-high', label: 'Qwen 4 High Thinking (Q8_0)', matchTags: [QWEN4_Q8_TAG], think: 'high', ollamaThink: 'high', numPredict: 8192, deepThink: false },
  { id: 'preset::qwen4-q8-max', label: 'Qwen 4 Extra High · Deep Think (Q8_0)', matchTags: [QWEN4_Q8_TAG], think: 'max', ollamaThink: 'high', numPredict: 16384, deepThink: true },
  { id: 'preset::kat-coder-dev', label: 'KAT-Coder V2.5 Dev (35B-A3B · Fast Coder)', matchTags: [KAT_CODER_TAG], think: 'false', ollamaThink: 'false', numPredict: 8192, deepThink: false },
  { id: 'preset::nanbeige-q6', label: 'Nanbeige 4.3 33B (Q6_K · Agentic Coder)', matchTags: [NANBEIGE_Q6_TAG], think: 'medium', ollamaThink: 'medium', numPredict: 8192, deepThink: false },
  { id: 'preset::nanbeige-q8', label: 'Nanbeige 4.3 33B (Q8_0 · Max Quality)', matchTags: [NANBEIGE_Q8_TAG], think: 'high', ollamaThink: 'high', numPredict: 8192, deepThink: false },
  { id: 'preset::flux-cyber-fast', category: 'cyber', label: 'Flux CyberAgent 35B-A3B (Q6_K · Fast · Abliterated)', matchTags: [FLUX_CYBER_Q6_TAG], think: 'false', ollamaThink: 'false', numPredict: 8192, deepThink: false },
  { id: 'preset::flux-cyber-think', category: 'cyber', label: 'Flux CyberAgent 35B-A3B (Q6_K · Thinking · Abliterated)', matchTags: [FLUX_CYBER_Q6_TAG], think: 'high', ollamaThink: 'high', numPredict: 8192, deepThink: false },
];

let installedModelNames = new Set();

function resolveModelSelection(val) {
  if (!val) return { model: '', think: 'false', numPredict: 4096, deepThink: false, preset: null };
  const preset = MODEL_PRESETS.find((p) => p.id === val);
  const uiThink = $('thinkSelect').value;
  if (preset) {
    const model = preset.matchTags.find((t) => installedModelNames.has(t)) || '';
    const isPresetExtra = uiThink === 'max';
    const sendThink = (model === QWEN4_Q8_TAG && isPresetExtra) ? 'high' : uiThink;
    return {
      model,
      think: sendThink,
      numPredict: isPresetExtra ? 16384 : preset.numPredict,
      deepThink: preset.deepThink || isPresetExtra,
      preset,
    };
  }
  const numPredict = uiThink === 'max' ? 16384 : (uiThink === 'high' ? 8192 : (uiThink === 'medium' ? 6144 : 4096));
  const sendThink = (val === QWEN4_Q8_TAG && uiThink === 'max') ? 'high' : uiThink;
  return { model: val, think: sendThink, numPredict, deepThink: uiThink === 'max', preset: null };
}

function resolveSecondModel(val) {
  if (!val) return null;
  const preset = MODEL_PRESETS.find((p) => p.id === val);
  if (preset) {
    const model = preset.matchTags.find((t) => installedModelNames.has(t)) || '';
    return model ? { model, think: preset.ollamaThink, numPredict: preset.numPredict } : null;
  }
  return { model: val, think: 'false', numPredict: 4096 };
}

function applyPresetThinkFromSelect() {
  const preset = MODEL_PRESETS.find((p) => p.id === $('modelSelect').value);
  if (preset) {
    $('thinkSelect').value = preset.think;
  }
}

function populateModelSelect(sel, data, prev, includeNone) {
  sel.innerHTML = '';
  if (includeNone) {
    const noneOpt = document.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = 'AI #2: None (Single AI)';
    if (!prev) noneOpt.selected = true;
    sel.appendChild(noneOpt);
  }
  if (!data.ok || !data.models.length) {
    if (!includeNone) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = data.error ? 'Ollama offline (start ollama serve)' : 'No local models installed';
      sel.appendChild(opt);
    }
    return [];
  }

  const availablePresets = MODEL_PRESETS.filter((p) => p.matchTags.some((t) => installedModelNames.has(t)));
  const generalPresets = availablePresets.filter((p) => !p.category);
  const cyberPresets = availablePresets.filter((p) => p.category === 'cyber');

  if (generalPresets.length) {
    const grpPre = document.createElement('optgroup');
    grpPre.label = 'Qwen 4 & KAT-Coder Presets';
    for (const p of generalPresets) {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.textContent = p.label;
      if (prev && prev === p.id) opt.selected = true;
      grpPre.appendChild(opt);
    }
    sel.appendChild(grpPre);
  }

  if (cyberPresets.length) {
    const grpCyber = document.createElement('optgroup');
    grpCyber.label = 'Cybersecurity';
    for (const p of cyberPresets) {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.textContent = p.label;
      if (prev && prev === p.id) opt.selected = true;
      grpCyber.appendChild(opt);
    }
    sel.appendChild(grpCyber);
  }

  const grpAll = document.createElement('optgroup');
  grpAll.label = 'All Local Models';
  for (const m of data.models) {
    const opt = document.createElement('option');
    opt.value = m.name;
    opt.textContent = `${m.name} (${m.size_gb} GB${m.quant ? ' · ' + m.quant : ''})`;
    if (prev && prev === m.name) opt.selected = true;
    grpAll.appendChild(opt);
  }
  sel.appendChild(grpAll);

  // Auto-discovered unimported .gguf files found in PC folders (click to import to Ollama!)
  const disc = (data.discovered || []).filter((d) => !d.in_ollama && d.can_import_ollama);
  if (!includeNone && disc.length) {
    const grpDisc = document.createElement('optgroup');
    grpDisc.label = 'Discovered on PC (Select to Import)';
    for (const d of disc) {
      const opt = document.createElement('option');
      opt.value = `import::${d.path}`;
      opt.textContent = `+ Import: ${d.name} (${d.size_gb} GB${d.quant ? ' · ' + d.quant : ''})`;
      grpDisc.appendChild(opt);
    }
    sel.appendChild(grpDisc);
  }
  return availablePresets;
}

async function loadModels() {
  const data = await api('/api/models');
  const sel = $('modelSelect');
  const sel2 = $('modelSelect2');
  const prev = sel.value;
  const prev2 = sel2.value;

  if (!data.ok || !data.models.length) {
    installedModelNames = new Set();
    populateModelSelect(sel, data, prev, false);
    populateModelSelect(sel2, data, prev2, true);
    $('vramStatus').textContent = 'VRAM: offline';
    return;
  }

  installedModelNames = new Set(data.models.map((m) => m.name));
  const availablePresets = populateModelSelect(sel, data, prev, false);
  populateModelSelect(sel2, data, prev2, true);

  let totalVram = 0;
  for (const m of data.models) totalVram += m.loaded_vram_gb || 0;

  if (!prev) {
    if (availablePresets.some((p) => p.id === 'preset::qwen4-q4-medium')) {
      sel.value = 'preset::qwen4-q4-medium';
      applyPresetThinkFromSelect();
    } else {
      const prefer = ['arex2-agent:latest', QWEN4_Q8_TAG, QWEN4_OBLIT_Q4_TAG];
      const match = data.models.find((m) => prefer.includes(m.name));
      if (match) sel.value = match.name;
    }
  }
  $('vramStatus').textContent = totalVram > 0 ? `VRAM: ${totalVram.toFixed(1)} GB active` : 'VRAM: idle';
}

$('btnRefreshModels').onclick = loadModels;
if ($('btnScanModelDir')) {
  $('btnScanModelDir').onclick = async () => {
    const res = await api('/api/models/dirs/pick', { method: 'POST' });
    if (res && res.ok) {
      appendTerminal('', `Added AI model scan folder: ${res.added}`);
      await loadModels();
    }
  };
}
$('btnUnloadVram').onclick = async () => {
  await api('/api/models/unload', { method: 'POST' });
  await loadModels();
  appendTerminal('', 'Unloaded all local models from GPU VRAM.');
};

async function saveUiState(patch = {}) {
  await api('/api/state/ui', { method: 'POST', body: JSON.stringify(patch) });
}

$('modelSelect').addEventListener('change', async () => {
  const val = $('modelSelect').value;
  if (val.startsWith('import::')) {
    const fpath = val.slice('import::'.length);
    const fname = fpath.split(/[\\/]/).pop();
    const ok = confirm(`Import "${fname}" directly into Ollama so you can use it right now?\n\n${fpath}`);
    if (!ok) {
      await loadModels();
      return;
    }
    appendTerminal('', `Importing local GGUF into Ollama: ${fname} ...`);
    const res = await api('/api/models/import-gguf', {
      method: 'POST',
      body: JSON.stringify({ path: fpath }),
    });
    if (res && res.ok) {
      appendTerminal('', `Imported "${res.model}" successfully!`);
      await loadModels();
      $('modelSelect').value = res.model;
      saveUiState({ selected_model: res.model });
    } else {
      appendTerminal('', `Import failed: ${(res && res.error) || 'unknown error'}`);
      await loadModels();
    }
    return;
  }
  applyPresetThinkFromSelect();
  saveUiState({ selected_model: $('modelSelect').value, selected_think: $('thinkSelect').value });
});
$('modelSelect2').addEventListener('change', () => {
  saveUiState({ selected_model_2: $('modelSelect2').value });
});
$('pairModeSelect').addEventListener('change', () => {
  saveUiState({ pair_mode: $('pairModeSelect').value });
});
$('thinkSelect').addEventListener('change', () => {
  saveUiState({ selected_think: $('thinkSelect').value });
});
$('confirmSelect').addEventListener('change', () => {
  saveUiState({ confirm_policy: $('confirmSelect').value });
});

/* ── Persistent Brain Modal ── */
async function openBrainModal() {
  state.brainData = await api('/api/brain');
  renderBrainModal();
  $('brainModal').classList.remove('hidden');
}

function renderBrainModal() {
  const isProj = state.brainScope === 'project';
  $('tabBrainProject').classList.toggle('active', isProj);
  $('tabBrainGlobal').classList.toggle('active', !isProj);
  $('brainPathLabel').textContent = isProj ? state.brainData.project_path : state.brainData.global_path;
  $('brainTextarea').value = isProj ? (state.brainData.project_content || '') : (state.brainData.global_content || '');
  $('brainSavedMsg').textContent = '';
}

$('btnBrain').onclick = openBrainModal;
$('btnCloseBrain').onclick = () => $('brainModal').classList.add('hidden');
$('tabBrainProject').onclick = () => {
  state.brainData.global_content = $('brainTextarea').value;
  state.brainScope = 'project';
  renderBrainModal();
};
$('tabBrainGlobal').onclick = () => {
  state.brainData.project_content = $('brainTextarea').value;
  state.brainScope = 'global';
  renderBrainModal();
};
$('btnSaveBrain').onclick = async () => {
  const content = $('brainTextarea').value;
  if (state.brainScope === 'project') state.brainData.project_content = content;
  else state.brainData.global_content = content;
  const res = await api('/api/brain', {
    method: 'POST',
    body: JSON.stringify({ scope: state.brainScope, content }),
  });
  $('brainSavedMsg').textContent = res.ok ? 'Saved to brain.md!' : 'Save failed';
};

/* ── Saved Conversations ── */
function newChatId() { return 'chat_' + Date.now().toString(36); }

async function loadSavedChats(autoSelectLatest = false) {
  const data = await api(`/api/chats?project=${encodeURIComponent(state.activeProject)}`);
  state.savedChats = data.chats || [];
  if (autoSelectLatest && state.savedChats.length) {
    const preferredId = state.uiState?.last_chat_id;
    const target = state.savedChats.find((c) => c.id === preferredId) || state.savedChats[0];
    state.chatId = target.id;
    state.chatTitle = target.title;
    state.chatHistory = target.history || [];
    state.uiTurns = target.ui_turns || [];
    renderSavedChatHistory();
  }
  const list = $('chatList');
  list.innerHTML = '';
  for (const c of state.savedChats) {
    const row = document.createElement('div');
    row.className = 'chat-item' + (c.id === state.chatId ? ' active' : '');
    row.innerHTML = `<span class="chat-item-name" title="${escapeHtml(c.title)}">💬 ${escapeHtml(c.title)}</span><span class="icon-btn" data-del="${escapeHtml(c.id)}">×</span>`;
    row.onclick = async (e) => {
      if (e.target.dataset.del) {
        await api('/api/chats/delete', { method: 'POST', body: JSON.stringify({ id: c.id }) });
        if (state.chatId === c.id) startNewChat();
        await loadSavedChats();
        return;
      }
      state.chatId = c.id;
      state.chatTitle = c.title;
      state.chatHistory = c.history || [];
      state.uiTurns = c.ui_turns || [];
      if (c.model) $('modelSelect').value = c.model;
      saveUiState({ last_chat_id: c.id });
      renderSavedChatHistory();
      loadSavedChats();
    };
    list.appendChild(row);
  }
}

async function persistChat() {
  if (!state.chatId || !state.uiTurns.length) return;
  await api('/api/chats/save', {
    method: 'POST',
    body: JSON.stringify({
      id: state.chatId,
      title: state.chatTitle,
      project: state.activeProject,
      model: $('modelSelect').value,
      history: state.chatHistory,
      ui_turns: state.uiTurns,
    }),
  });
  await saveUiState({ last_chat_id: state.chatId, selected_model: $('modelSelect').value });
  loadSavedChats();
}

function startNewChat() {
  state.chatId = newChatId();
  state.chatTitle = 'New Chat';
  state.chatHistory = [];
  state.uiTurns = [];
  $('chatMessages').innerHTML = `<div class="chat-welcome"><div class="welcome-badge">Local Models Only</div><p>Pick any local model below. Type <code>@</code> to attach project files, <code>/</code> for quick commands, or paste images for vision models.</p></div>`;
  loadSavedChats();
}

function renderSavedChatHistory() {
  const chat = $('chatMessages');
  chat.innerHTML = '';
  for (const t of state.uiTurns) {
    const div = document.createElement('div');
    div.className = 'msg ' + (t.role === 'user' ? 'msg-user' : 'msg-assistant');
    if (t.role === 'user') {
      div.textContent = t.text;
    } else {
      let html = '';
      if (t.thought) html += `<details class="thought-box"><summary>Thought</summary><div class="thought-body">${escapeHtml(t.thought)}</div></details>`;
      for (const tc of t.tools || []) {
        html += `<div class="tool-card"><div class="tool-card-head"><span>⚙ ${escapeHtml(tc.name)}</span><span class="${tc.is_error ? 'tool-status-err' : 'tool-status-ok'}">${tc.is_error ? 'error' : 'done'}</span></div></div>`;
      }
      html += `<div>${renderMarkdown(t.text || '')}</div>`;
      div.innerHTML = html;
    }
    chat.appendChild(div);
  }
  chat.scrollTop = chat.scrollHeight;
}

$('btnNewChat').onclick = startNewChat;
$('btnNewChatSide').onclick = startNewChat;

/* ── Projects & Explorer ── */
async function loadProjects() {
  const data = await api('/api/projects');
  state.projects = data.projects || [];
  state.activeProject = data.active_project || '';
  $('activeProjectPath').textContent = state.activeProject;
  $('activeProjectPath').title = state.activeProject;
  $('terminalCwd').textContent = state.activeProject;

  const list = $('projectList');
  list.innerHTML = '';
  for (const p of state.projects) {
    const row = document.createElement('div');
    row.className = 'project-item' + (p === state.activeProject ? ' active' : '');
    const name = p.split(/[\\/]/).filter(Boolean).pop() || p;
    row.innerHTML = `<span class="project-item-name" title="${escapeHtml(p)}">📁 ${escapeHtml(name)}</span>`;
    row.onclick = async () => {
      await api('/api/projects/select', { method: 'POST', body: JSON.stringify({ path: p }) });
      state.openTabs = [];
      state.activeTab = null;
      renderEditor();
      await loadProjects();
      await loadTree();
      startNewChat();
    };
    list.appendChild(row);
  }
}

async function pickFolder() {
  const data = await api('/api/projects/pick', { method: 'POST' });
  if (data.ok) {
    state.openTabs = [];
    state.activeTab = null;
    renderEditor();
    await loadProjects();
    await loadTree();
    startNewChat();
  }
}

$('btnAddFolder').onclick = pickFolder;
$('btnAddFolderSide').onclick = pickFolder;

async function loadTree() {
  const data = await api('/api/tree');
  state.treeItems = data.items || [];
  const tree = $('fileTree');
  tree.innerHTML = '';
  for (const item of state.treeItems) {
    const el = document.createElement('div');
    el.className = `tree-item ${item.type}` + (state.activeTab === item.path ? ' active' : '');
    el.style.paddingLeft = `${8 + item.depth * 14}px`;
    el.textContent = (item.type === 'dir' ? '▸ ' : '📄 ') + item.name;
    el.title = item.path;
    if (item.type === 'file') el.onclick = () => openFile(item.path);
    tree.appendChild(el);
  }
}
$('btnRefreshTree').onclick = loadTree;

/* ── Code Editor & Diffs ── */
window.openFile = async function openFile(relPath, diffText = '', beforeContent = null) {
  let tab = state.openTabs.find((t) => t.path === relPath);
  if (!tab) {
    const data = await api(`/api/file?path=${encodeURIComponent(relPath)}`);
    if (!data.ok) {
      appendTerminal('', `Cannot open ${relPath}: ${data.error}`, true);
      return;
    }
    tab = { path: relPath, content: data.content, savedContent: data.content, diff: diffText, beforeContent };
    state.openTabs.push(tab);
  } else if (diffText) {
    const data = await api(`/api/file?path=${encodeURIComponent(relPath)}`);
    if (data.ok) {
      tab.content = data.content;
      tab.savedContent = data.content;
      tab.diff = diffText;
      if (beforeContent !== null) tab.beforeContent = beforeContent;
    }
  }
  state.activeTab = relPath;
  state.showDiff = false;
  renderEditor();
  loadTree();
};

function syncEditorVisuals() {
  const val = $('codeEditor').value || '';
  const lines = val.split('\n').length;
  $('lineNumbers').textContent = Array.from({ length: lines }, (_, i) => i + 1).join('\n');
  const lang = detectLang(state.activeTab);
  $('langBadge').textContent = lang.toUpperCase();
  $('codeHighlight').innerHTML = highlightCode(val, lang);
}

function renderEditor() {
  saveUiState({ open_tabs: state.openTabs.map((t) => t.path), active_tab: state.activeTab });
  const tabsEl = $('editorTabs');
  tabsEl.innerHTML = '';
  for (const t of state.openTabs) {
    const el = document.createElement('div');
    el.className = 'editor-tab' + (t.path === state.activeTab ? ' active' : '');
    const dirty = t.content !== t.savedContent ? ' ●' : '';
    const fname = t.path.split('/').pop();
    el.innerHTML = `<span>${escapeHtml(fname + dirty)}</span><span class="icon-btn" data-close="${escapeHtml(t.path)}">×</span>`;
    el.onclick = (e) => {
      if (e.target.dataset.close) {
        state.openTabs = state.openTabs.filter((x) => x.path !== t.path);
        if (state.activeTab === t.path) {
          state.activeTab = state.openTabs.length ? state.openTabs[state.openTabs.length - 1].path : null;
        }
        renderEditor();
        return;
      }
      state.activeTab = t.path;
      state.showDiff = false;
      renderEditor();
    };
    tabsEl.appendChild(el);
  }

  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (!active) {
    $('emptyEditor').classList.remove('hidden');
    $('codePane').classList.add('hidden');
    $('diffPane').classList.add('hidden');
    $('diffBanner').classList.add('hidden');
    $('btnSaveFile').disabled = true;
    $('saveState').textContent = '';
    $('langBadge').textContent = '';
    return;
  }

  $('emptyEditor').classList.add('hidden');
  $('btnSaveFile').disabled = active.content === active.savedContent;
  $('saveState').textContent = active.content !== active.savedContent ? 'Unsaved' : '';

  if (active.diff) {
    $('diffBanner').classList.remove('hidden');
    $('diffBannerTitle').textContent = `AI updated ${active.path}`;
    $('btnRevertDiff').classList.toggle('hidden', active.beforeContent === null || active.beforeContent === undefined);
  } else {
    $('diffBanner').classList.add('hidden');
  }

  if (state.showDiff && active.diff) {
    $('codePane').classList.add('hidden');
    $('diffPane').classList.remove('hidden');
    $('diffPane').innerHTML = renderColorizedDiff(active.diff);
    $('btnToggleDiff').textContent = 'Show Code';
  } else {
    $('diffPane').classList.add('hidden');
    $('codePane').classList.remove('hidden');
    $('codeEditor').value = active.content;
    syncEditorVisuals();
    $('btnToggleDiff').textContent = 'View Diff';
  }
}

$('codeEditor').addEventListener('input', () => {
  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (!active) return;
  active.content = $('codeEditor').value;
  syncEditorVisuals();
  $('btnSaveFile').disabled = active.content === active.savedContent;
  $('saveState').textContent = active.content !== active.savedContent ? 'Unsaved' : '';
});

$('codeEditor').addEventListener('scroll', () => {
  $('lineNumbers').scrollTop = $('codeEditor').scrollTop;
  $('codeHighlight').scrollTop = $('codeEditor').scrollTop;
  $('codeHighlight').scrollLeft = $('codeEditor').scrollLeft;
});

$('codeEditor').addEventListener('keydown', (e) => {
  if (e.key === 'Tab') {
    e.preventDefault();
    const ta = $('codeEditor');
    const s = ta.selectionStart;
    ta.value = ta.value.slice(0, s) + '    ' + ta.value.slice(ta.selectionEnd);
    ta.selectionStart = ta.selectionEnd = s + 4;
    ta.dispatchEvent(new Event('input'));
  }
});

async function saveActiveFile() {
  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (!active) return;
  const res = await api('/api/file', {
    method: 'POST',
    body: JSON.stringify({ path: active.path, content: active.content }),
  });
  if (res.ok) {
    active.savedContent = active.content;
    renderEditor();
  }
}

$('btnSaveFile').onclick = saveActiveFile;
$('btnToggleDiff').onclick = () => { state.showDiff = !state.showDiff; renderEditor(); };
$('btnDismissDiff').onclick = () => {
  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (active) { active.diff = ''; active.beforeContent = null; }
  state.showDiff = false;
  renderEditor();
};
$('btnRevertDiff').onclick = async () => {
  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (!active || active.beforeContent === null || active.beforeContent === undefined) return;
  const res = await api('/api/file/revert', {
    method: 'POST',
    body: JSON.stringify({ path: active.path, content: active.beforeContent }),
  });
  if (res.ok) {
    active.content = active.savedContent = active.beforeContent;
    active.diff = '';
    active.beforeContent = null;
    state.showDiff = false;
    renderEditor();
  }
};

$('btnNewFile').onclick = async () => {
  const rel = prompt('New file path (relative to active project):', 'new_script.py');
  if (!rel) return;
  await api('/api/file', { method: 'POST', body: JSON.stringify({ path: rel, content: '' }) });
  await loadTree();
  await openFile(rel);
};

window.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    saveActiveFile();
  }
});

/* ── Terminal ── */
function appendTerminal(cmd, out, isErr = false) {
  const log = $('terminalLog');
  if (cmd) {
    const c = document.createElement('div');
    c.className = 'term-cmd';
    c.textContent = `> ${cmd}`;
    log.appendChild(c);
  }
  if (out) {
    const o = document.createElement('div');
    o.className = isErr ? 'term-err' : 'term-out';
    o.textContent = out;
    log.appendChild(o);
  }
  log.scrollTop = log.scrollHeight;
}

$('terminalForm').onsubmit = async (e) => {
  e.preventDefault();
  const cmd = $('terminalInput').value.trim();
  if (!cmd) return;
  $('terminalInput').value = '';
  appendTerminal(cmd, 'Running...');
  const res = await api('/api/terminal', { method: 'POST', body: JSON.stringify({ command: cmd }) });
  $('terminalLog').lastChild.remove();
  appendTerminal('', res.terminal_out || `(exit ${res.exit_code})`, res.exit_code !== 0);
  await loadTree();
};
$('btnClearTerminal').onclick = () => { $('terminalLog').innerHTML = ''; };

/* ── @Mentions, /Slash Commands & Image Attachments ── */
function renderAttachmentChips() {
  const box = $('attachmentChips');
  box.innerHTML = '';
  if (!state.attachments.length && !state.mentionedFiles.length) {
    box.classList.add('hidden');
    return;
  }
  box.classList.remove('hidden');
  state.mentionedFiles.forEach((f, idx) => {
    const c = document.createElement('div');
    c.className = 'att-chip';
    c.innerHTML = `<span>📄 ${escapeHtml(f)}</span><span class="icon-btn">×</span>`;
    c.querySelector('.icon-btn').onclick = () => { state.mentionedFiles.splice(idx, 1); renderAttachmentChips(); };
    box.appendChild(c);
  });
  state.attachments.forEach((img, idx) => {
    const c = document.createElement('div');
    c.className = 'att-chip';
    c.innerHTML = `<img src="${img.dataUrl}" /><span>${escapeHtml(img.name)}</span><span class="icon-btn">×</span>`;
    c.querySelector('.icon-btn').onclick = () => { state.attachments.splice(idx, 1); renderAttachmentChips(); };
    box.appendChild(c);
  });
}

function addImageFile(file) {
  const reader = new FileReader();
  reader.onload = () => {
    const dataUrl = reader.result;
    const b64 = String(dataUrl).split(',')[1] || '';
    state.attachments.push({ name: file.name || 'screenshot.png', b64, dataUrl });
    renderAttachmentChips();
  };
  reader.readAsDataURL(file);
}

$('btnAttachImg').onclick = () => $('fileAttachInput').click();
$('fileAttachInput').onchange = (e) => {
  for (const f of e.target.files) addImageFile(f);
  e.target.value = '';
};
$('promptInput').addEventListener('paste', (e) => {
  for (const item of e.clipboardData?.items || []) {
    if (item.type.startsWith('image/')) {
      const f = item.getAsFile();
      if (f) addImageFile(f);
    }
  }
});

$('promptInput').addEventListener('input', () => {
  const val = $('promptInput').value;
  const popup = $('mentionPopup');

  const atMatch = val.match(/@([^\s@]*)$/);
  if (atMatch) {
    const q = atMatch[1].toLowerCase();
    const matches = state.treeItems.filter((i) => i.type === 'file' && i.path.toLowerCase().includes(q)).slice(0, 12);
    if (matches.length) {
      popup.innerHTML = '';
      for (const m of matches) {
        const row = document.createElement('div');
        row.className = 'mention-item';
        row.innerHTML = `<span>📄 ${escapeHtml(m.name)}</span><span class="mention-desc">${escapeHtml(m.path)}</span>`;
        row.onclick = () => {
          $('promptInput').value = val.replace(/@([^\s@]*)$/, `@${m.path} `);
          if (!state.mentionedFiles.includes(m.path)) state.mentionedFiles.push(m.path);
          renderAttachmentChips();
          popup.classList.add('hidden');
          $('promptInput').focus();
        };
        popup.appendChild(row);
      }
      popup.classList.remove('hidden');
      return;
    }
  }

  if (val.startsWith('/') && !val.includes(' ')) {
    const q = val.toLowerCase();
    const matches = SLASH_COMMANDS.filter((c) => c.cmd.startsWith(q));
    if (matches.length) {
      popup.innerHTML = '';
      for (const c of matches) {
        const row = document.createElement('div');
        row.className = 'mention-item';
        row.innerHTML = `<span>${escapeHtml(c.cmd)}</span><span class="mention-desc">${escapeHtml(c.desc)}</span>`;
        row.onclick = () => {
          popup.classList.add('hidden');
          if (c.cmd === '/clear') { $('promptInput').value = ''; startNewChat(); return; }
          $('promptInput').value = c.text;
          $('promptInput').focus();
        };
        popup.appendChild(row);
      }
      popup.classList.remove('hidden');
      return;
    }
  }
  popup.classList.add('hidden');
});

/* ── Agent Mode & Streaming ── */
for (const btn of document.querySelectorAll('.mode-btn')) {
  btn.onclick = () => {
    document.querySelectorAll('.mode-btn').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    state.mode = btn.dataset.mode;
  };
}

function setStreaming(flag) {
  state.streaming = flag;
  $('btnSend').classList.toggle('hidden', flag);
  $('btnStop').classList.toggle('hidden', !flag);
}

$('btnStop').onclick = async () => {
  await api('/api/chat/stop', { method: 'POST' });
  setStreaming(false);
};

async function sendMessage() {
  const text = $('promptInput').value.trim();
  const resolved = resolveModelSelection($('modelSelect').value);
  const model = resolved.model;
  const resolved2 = resolveSecondModel($('modelSelect2').value);
  const targetMatch = text.match(/^@(ai1|ai2)\b[\s,:]*/i);
  const pairMode = targetMatch ? targetMatch[1].toLowerCase() : ($('pairModeSelect').value || 'review');
  const cleanPrompt = targetMatch ? (text.slice(targetMatch[0].length).trim() || text) : text;
  if ((!text && !state.attachments.length) || state.streaming) return;
  if (!model && pairMode !== 'ai2') { alert('No local Ollama model selected.'); return; }
  if (pairMode === 'ai2' && (!resolved2 || !resolved2.model)) { alert('Select AI #2 in the second dropdown first.'); return; }
  $('mentionPopup').classList.add('hidden');

  if (!state.chatId) state.chatId = newChatId();
  if (state.chatTitle === 'New Chat' && text) state.chatTitle = text.slice(0, 42);

  $('promptInput').value = '';
  const chat = $('chatMessages');
  const welcome = chat.querySelector('.chat-welcome');
  if (welcome) welcome.remove();

  const imgsToSend = state.attachments.map((a) => a.b64);
  const imgPreviews = state.attachments.map((a) => a.dataUrl);
  const filesMentioned = [...state.mentionedFiles];
  state.attachments = [];
  state.mentionedFiles = [];
  renderAttachmentChips();

  const userDiv = document.createElement('div');
  userDiv.className = 'msg msg-user';
  if (imgPreviews.length) {
    const imgsEl = document.createElement('div');
    imgsEl.className = 'msg-images';
    for (const src of imgPreviews) { const im = document.createElement('img'); im.src = src; imgsEl.appendChild(im); }
    userDiv.appendChild(imgsEl);
  }
  const uTxt = document.createElement('div');
  uTxt.textContent = text;
  userDiv.appendChild(uTxt);
  chat.appendChild(userDiv);

  const botDiv = document.createElement('div');
  botDiv.className = 'msg msg-assistant';
  const thoughtBox = document.createElement('details');
  thoughtBox.className = 'thought-box hidden';
  thoughtBox.innerHTML = '<summary>Thought (live)</summary><div class="thought-body"></div>';
  const stepsBox = document.createElement('div');
  const contentDiv = document.createElement('div');
  contentDiv.innerHTML = `<span style="color:var(--muted);font-size:12px;">⏳ Waiting for ${pairMode === 'ai2' ? 'AI #2' : 'AI #1'}...</span>`;
  botDiv.append(thoughtBox, stepsBox, contentDiv);
  chat.appendChild(botDiv);
  chat.scrollTop = chat.scrollHeight;

  let activeContext = cleanPrompt;
  for (const rel of filesMentioned) {
    const f = await api(`/api/file?path=${encodeURIComponent(rel)}`);
    if (f.ok) activeContext += `\n\n[Attached file: ${rel}]\n\`\`\`\n${f.content.slice(0, 12000)}\n\`\`\``;
  }
  const active = state.openTabs.find((t) => t.path === state.activeTab);
  if (active && !filesMentioned.includes(active.path)) {
    activeContext += `\n\n[Open editor tab: ${active.path}]`;
  }

  const userMsg = { role: 'user', content: activeContext };
  if (imgsToSend.length) userMsg.images = imgsToSend;
  state.chatHistory.push(userMsg);
  state.uiTurns.push({ role: 'user', text });
  persistChat();

  setStreaming(true);
  let thoughtText = '';
  let replyText = '';
  let secondText = '';
  let secondBox = null;
  let secondBody = null;
  let currentToolBody = null;
  let currentToolHead = null;
  const turnTools = [];

  try {
    const res = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model,
        model2: resolved2 ? resolved2.model : '',
        think2: resolved2 ? resolved2.think : 'false',
        num_predict2: resolved2 ? resolved2.numPredict : 4096,
        pair_mode: pairMode,
        history: state.chatHistory,
        mode: state.mode,
        think: resolved.think,
        deep_think: resolved.deepThink,
        confirm_policy: $('confirmSelect').value,
        num_ctx: parseInt($('ctxSelect').value, 10),
        num_predict: resolved.numPredict,
      }),
    });

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop() || '';

      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.type === 'context_usage') {
          updateContextMeter(ev.used || 0, ev.limit || parseInt($('ctxSelect').value, 10));
        } else if (ev.type === 'context_trimmed') {
          refreshContextModeBadge();
          const tp = document.createElement('div');
          tp.className = 'trim-pill';
          tp.textContent = `✂ Auto-trimmed ${ev.dropped} old msgs (${(ev.before / 1000).toFixed(1)}K → ${(ev.after / 1000).toFixed(1)}K)`;
          stepsBox.appendChild(tp);
        } else if (ev.type === 'thought') {
          thoughtBox.classList.remove('hidden');
          thoughtText += ev.delta;
          thoughtBox.querySelector('.thought-body').textContent = thoughtText;
          if (!replyText) {
            contentDiv.innerHTML = `<span style="color:var(--muted);font-size:12px;">🧠 Thinking... (${thoughtText.length} chars — click Thought above to watch)</span>`;
          }
        } else if (ev.type === 'token') {
          replyText += ev.delta;
          contentDiv.innerHTML = renderMarkdown(replyText);
        } else if (ev.type === 'approval_needed') {
          if (!replyText) contentDiv.innerHTML = '';
          const ap = document.createElement('div');
          ap.className = 'approval-card' + (ev.danger ? ' danger' : '');
          const label = ev.danger ? '⚠ INSTALLER / SYSTEM COMMAND — APPROVAL REQUIRED' : '🛡 Confirm Command Before Running';
          const cmdText = ev.command || JSON.stringify(ev.args || {});
          ap.innerHTML = `
            <div class="approval-head"><span>${label}</span><span>${escapeHtml(ev.tool)}</span></div>
            <code class="approval-cmd">${escapeHtml(cmdText)}</code>
            <div class="approval-reason">${escapeHtml(ev.reason || '')}</div>
            <div class="approval-actions">
              <button class="btn-allow">Allow &amp; Run</button>
              <button class="btn-deny">Reject / Block</button>
              <span class="approval-status" style="font-size:11px;color:var(--muted);">Waiting for you...</span>
            </div>`;
          const btnAllow = ap.querySelector('.btn-allow');
          const btnDeny = ap.querySelector('.btn-deny');
          const stEl = ap.querySelector('.approval-status');
          const respond = async (approved) => {
            btnAllow.disabled = true;
            btnDeny.disabled = true;
            stEl.textContent = approved ? 'Approved — running...' : 'Blocked by user.';
            await api('/api/chat/approve', {
              method: 'POST',
              body: JSON.stringify({ approval_id: ev.approval_id, approved }),
            });
          };
          btnAllow.onclick = () => respond(true);
          btnDeny.onclick = () => respond(false);
          stepsBox.appendChild(ap);
        } else if (ev.type === 'tool_start') {
          if (!replyText) contentDiv.innerHTML = '';
          const card = document.createElement('div');
          card.className = 'tool-card';
          card.innerHTML = `<div class="tool-card-head"><span>⚙ ${escapeHtml(ev.name)}</span><span>running...</span></div><div class="tool-card-body">${escapeHtml(JSON.stringify(ev.args))}</div>`;
          currentToolHead = card.querySelector('.tool-card-head');
          currentToolBody = card.querySelector('.tool-card-body');
          currentToolHead.onclick = () => currentToolBody.classList.toggle('hidden');
          stepsBox.appendChild(card);
        } else if (ev.type === 'tool_end') {
          turnTools.push({ name: ev.name, is_error: ev.is_error });
          if (currentToolHead && currentToolBody) {
            const okTag = ev.is_error ? '<span class="tool-status-err">error</span>' : '<span class="tool-status-ok">done</span>';
            currentToolHead.innerHTML = `<span>⚙ ${escapeHtml(ev.name)}</span>${okTag}`;
            currentToolBody.textContent = ev.diff || ev.output || '';
          }
          if (ev.file_changed) {
            await loadTree();
            await openFile(ev.file_changed, ev.diff || '', ev.before_content ?? null);
          }
          if (ev.terminal_cmd) {
            appendTerminal(ev.terminal_cmd, ev.terminal_out || `(exit ${ev.exit_code})`, ev.exit_code !== 0);
            await loadTree();
          }
          if (ev.brain_updated) {
            appendTerminal('', `Updated ${ev.brain_updated} brain.md memory.`);
          }
        } else if (ev.type === 'second_start') {
          if (!secondBox) {
            secondBox = document.createElement('div');
            secondBox.className = 'second-ai-box';
            const tag = ev.mode === 'parallel' ? '⚡ AI #2 Parallel' : (ev.mode === 'team' ? '🛠️ AI #2 Collaborating' : '🤝 AI #2 Review');
            secondBox.innerHTML = `<div class="second-ai-head">${tag} (${escapeHtml(ev.model || '')})</div><div class="second-ai-body">Thinking...</div>`;
            secondBody = secondBox.querySelector('.second-ai-body');
            botDiv.appendChild(secondBox);
          }
        } else if (ev.type === 'second_token') {
          secondText += ev.delta;
          if (secondBody) secondBody.innerHTML = renderMarkdown(secondText);
        } else if (ev.type === 'lesson_saved') {
          const lp = document.createElement('div');
          lp.className = 'lesson-pill';
          lp.textContent = `🧠 Harness² Lesson Saved: ${ev.rule || ''}`;
          stepsBox.appendChild(lp);
        } else if (ev.type === 'done') {
          if (ev.history) state.chatHistory = ev.history;
          state.uiTurns.push({ role: 'assistant', text: replyText, thought: thoughtText, tools: turnTools });
          persistChat();
        } else if (ev.type === 'error') {
          contentDiv.innerHTML += `<div class="term-err">${escapeHtml(ev.message)}</div>`;
        }
        chat.scrollTop = chat.scrollHeight;
      }
    }
  } catch (err) {
    contentDiv.innerHTML += `<div class="term-err">${escapeHtml(err.message)}</div>`;
  } finally {
    setStreaming(false);
    loadModels();
  }
}

function updateContextMeter(usedTokens, limitTokens) {
  const txt = $('ctxMeterText');
  const fill = $('ctxMeterFill');
  if (!txt || !fill) return;
  const limit = limitTokens || parseInt($('ctxSelect').value, 10) || 32768;
  const used = Math.max(0, usedTokens || 0);
  state.lastUsedTokens = used;
  const pct = Math.min(100, Math.round((used / limit) * 100));
  txt.textContent = `${(used / 1000).toFixed(used >= 1000 ? 1 : 0)}K / ${Math.round(limit / 1000)}K`;
  fill.style.width = `${pct}%`;
  fill.classList.toggle('warn', pct >= 70 && pct < 88);
  fill.classList.toggle('hot', pct >= 88);
  refreshContextModeBadge();
}

async function refreshContextModeBadge() {
  const badge = $('ctxModeBadge');
  const txt = $('ctxModeBadgeText');
  if (!badge || !txt) return;
  try {
    const s = await api('/api/context-stats');
    const tok = s.saved_tokens_est || 0;
    const savedLabel = tok >= 1000 ? `${(tok / 1000).toFixed(1)}K` : `${tok}`;
    txt.textContent = s.count > 0 ? `Saved ~${savedLabel} tok (${s.count})` : 'FTS5: 0';
    badge.classList.toggle('saving', s.count > 0);
    const lines = (s.recent || []).slice(0, 5).map((r) => `• ${r.id} (${r.source}): ${r.total_lines} lines`);
    badge.title = s.count > 0
      ? `Context Mode (SQLite FTS5)\nIndexed: ${s.count} outputs (${(s.total_chars || 0).toLocaleString()} chars)\nEst. saved: ~${tok.toLocaleString()} tokens\n\nRecent:\n${lines.join('\n')}`
      : 'Context Mode (SQLite FTS5): Auto-indexes tool outputs over 2,500 chars';
  } catch {
    txt.textContent = 'FTS5';
  }
}

if ($('ctxModeBadge')) $('ctxModeBadge').onclick = refreshContextModeBadge;

function estimateHistoryTokens() {
  let chars = 600;
  for (const m of state.chatHistory || []) {
    chars += String(m.content || '').length;
  }
  return Math.round(chars / 3.5);
}

$('ctxSelect').addEventListener('change', () => updateContextMeter(state.lastUsedTokens || estimateHistoryTokens()));

$('btnSend').onclick = sendMessage;
$('promptInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});

/* ── Voice Test Button (Web Speech API, normal English voice) ── */
function pickEnglishVoice() {
  const voices = window.speechSynthesis ? speechSynthesis.getVoices() : [];
  return (
    voices.find((v) => v.lang === 'en-US' && /natural|neural/i.test(v.name)) ||
    voices.find((v) => v.lang === 'en-US' && /google/i.test(v.name)) ||
    voices.find((v) => v.lang === 'en-US' && /microsoft/i.test(v.name)) ||
    voices.find((v) => v.lang === 'en-US') ||
    voices.find((v) => v.lang.startsWith('en')) ||
    null
  );
}

function lastAssistantText() {
  // Find the most recent assistant message in the chat and strip markdown noise
  const msgs = document.querySelectorAll('#chatMessages .msg, #chatMessages .message, #chatMessages .chat-msg');
  let text = '';
  for (let i = msgs.length - 1; i >= 0; i--) {
    const el = msgs[i];
    const cls = el.className || '';
    if (/assistant|agent|ai|bot|response/i.test(cls) && !/user|human|you/i.test(cls)) {
      text = el.innerText || '';
      break;
    }
  }
  if (!text) {
    // Fallback: last message bubble that isn't the user's
    const all = document.querySelectorAll('#chatMessages > *');
    for (let i = all.length - 1; i >= 0; i--) {
      if (!/user|human/i.test(all[i].className || '')) { text = all[i].innerText || ''; break; }
    }
  }
  return text
    .replace(/```[\s\S]*?```/g, ' code block. ')
    .replace(/[*_#`>|]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 600);
}

function speakTest() {
  const btn = $('btnVoiceTest');
  if (!('speechSynthesis' in window)) {
    btn.textContent = '🔇 Not supported';
    return;
  }
  // Toggle: if already speaking, stop and reset
  if (speechSynthesis.speaking && !speechSynthesis.paused) {
    speechSynthesis.cancel();
    btn.textContent = '🔊 Test — Voice';
    return;
  }
  speechSynthesis.cancel();
  const reply = lastAssistantText();
  const phrase = reply || 'Test. Voice. Everything works.';
  const u = new SpeechSynthesisUtterance(phrase);
  const v = pickEnglishVoice();
  if (v) u.voice = v;
  u.lang = v ? v.lang : 'en-US';
  btn.textContent = '⏹ Stop';
  u.onend = () => { btn.textContent = '🔊 Test — Voice'; };
  u.onerror = () => { btn.textContent = '🔊 Test — Voice'; };
  speechSynthesis.speak(u);
}

$('btnVoiceTest').onclick = speakTest;
if ('speechSynthesis' in window) speechSynthesis.onvoiceschanged = () => speechSynthesis.getVoices();

/* ── Mic Button (Web Speech Recognition → dictation into prompt box) ── */
let micRecognition = null;
let micActive = false;

function initMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = $('btnMic');
  if (!SR) {
    btn.textContent = '🎤 N/A';
    btn.title = 'Speech recognition not supported in this browser';
    btn.disabled = true;
    return;
  }
  micRecognition = new SR();
  micRecognition.lang = 'en-US';
  micRecognition.continuous = false;
  micRecognition.interimResults = true;

  micRecognition.onresult = (e) => {
    let finalText = '';
    let interimText = '';
    for (let i = e.resultIndex; i < e.results.length; i++) {
      if (e.results[i].isFinal) finalText += e.results[i][0].transcript;
      else interimText += e.results[i][0].transcript;
    }
    const input = $('promptInput');
    if (finalText) {
      input.value = (input.value ? input.value.replace(/\s+$/, '') + ' ' : '') + finalText.trim();
    }
    btn.textContent = interimText ? `🎤 "${interimText.trim().slice(0, 20)}…"` : '👂 Listening...';
    input.dispatchEvent(new Event('input'));
  };

  micRecognition.onend = () => {
    micActive = false;
    btn.textContent = '🎤 Mic';
    btn.classList.remove('listening');
  };

  micRecognition.onerror = (e) => {
    micActive = false;
    btn.textContent = e.error === 'not-allowed' ? '🎤 Blocked' : '🎤 Mic';
    btn.title = e.error === 'not-allowed' ? 'Microphone permission denied' : 'Speech recognition error: ' + e.error;
  };

  btn.onclick = () => {
    if (micActive) {
      micRecognition.stop();
    } else {
      // Stop any ongoing speech so the mic doesn't hear the speakers
      if ('speechSynthesis' in window) speechSynthesis.cancel();
      try { micRecognition.start(); } catch (_) { /* already started */ }
      micActive = true;
      btn.textContent = '👂 Listening...';
    }
  };
}

initMic();

/* ── Draggable Panel Splitters ── */
function initResizers() {
  const wb = $('workbench');
  let drag = null;
  $('resizerLeft').onmousedown = (e) => { drag = { type: 'left', x: e.clientX, w: $('leftSidebar').offsetWidth }; };
  $('resizerRight').onmousedown = (e) => { drag = { type: 'right', x: e.clientX, w: $('rightAgent').offsetWidth }; };
  $('resizerTerm').onmousedown = (e) => { drag = { type: 'term', y: e.clientY, h: $('terminalPane').offsetHeight }; };
  window.addEventListener('mousemove', (e) => {
    if (!drag) return;
    if (drag.type === 'left') wb.style.setProperty('--left-w', `${Math.max(170, Math.min(420, drag.w + (e.clientX - drag.x)))}px`);
    if (drag.type === 'right') wb.style.setProperty('--right-w', `${Math.max(300, Math.min(680, drag.w - (e.clientX - drag.x)))}px`);
    if (drag.type === 'term') $('terminalPane').style.height = `${Math.max(90, Math.min(460, drag.h - (e.clientY - drag.y)))}px`;
  });
  window.addEventListener('mouseup', () => { drag = null; });
}

(async function init() {
  initResizers();
  state.chatId = newChatId();
  await loadModels();
  const projData = await api('/api/projects');
  state.uiState = projData.ui || {};
  await loadProjects();
  if (state.uiState.selected_model && [...$('modelSelect').options].some((o) => o.value === state.uiState.selected_model)) {
    $('modelSelect').value = state.uiState.selected_model;
    applyPresetThinkFromSelect();
  }
  if (state.uiState.selected_model_2 !== undefined && [...$('modelSelect2').options].some((o) => o.value === state.uiState.selected_model_2)) {
    $('modelSelect2').value = state.uiState.selected_model_2;
  }
  if (state.uiState.pair_mode && [...$('pairModeSelect').options].some((o) => o.value === state.uiState.pair_mode)) {
    $('pairModeSelect').value = state.uiState.pair_mode;
  }
  if (state.uiState.selected_think && [...$('thinkSelect').options].some((o) => o.value === state.uiState.selected_think)) {
    $('thinkSelect').value = state.uiState.selected_think;
  }
  if (state.uiState.confirm_policy && [...$('confirmSelect').options].some((o) => o.value === state.uiState.confirm_policy)) {
    $('confirmSelect').value = state.uiState.confirm_policy;
  }
  await loadTree();
  await loadSavedChats(true);
  refreshContextModeBadge();
  for (const t of state.uiState.open_tabs || []) {
    await openFile(t);
  }
  if (state.uiState.active_tab) {
    await openFile(state.uiState.active_tab);
  }
})();
