/*
 * Editor Markdown WYSIWYG do Tae Notes.
 *
 * Usa Milkdown (ProseMirror + remark):
 * - Formatação imediata ao vivo (títulos, listas, tarefas, tabelas, código)
 * - Menu Slash ("/") estilo Notion
 * - Toolbar flutuante ao selecionar texto (Negrito, Itálico, Tachado, Código, Link)
 * - Syntax highlighting em blocos de código (highlight.js)
 * - Colar / arrastar imagens salvando automaticamente em assets/
 */
import {
  Editor,
  rootCtx,
  defaultValueCtx,
  editorViewCtx,
  editorViewOptionsCtx,
  remarkStringifyOptionsCtx,
  commandsCtx,
} from '@milkdown/kit/core';
import {
  commonmark,
  remarkPreserveEmptyLinePlugin,
  wrapInHeadingCommand,
  wrapInBulletListCommand,
  wrapInOrderedListCommand,
  wrapInBlockquoteCommand,
  createCodeBlockCommand,
  insertHrCommand,
  toggleStrongCommand,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
} from '@milkdown/kit/preset/commonmark';
import {
  gfm,
  insertTableCommand,
  toggleStrikethroughCommand,
} from '@milkdown/kit/preset/gfm';
import { history } from '@milkdown/kit/plugin/history';
import { clipboard } from '@milkdown/kit/plugin/clipboard';
import { indent } from '@milkdown/kit/plugin/indent';
import { trailing } from '@milkdown/kit/plugin/trailing';
import { cursor } from '@milkdown/kit/plugin/cursor';
import { $prose, getMarkdown } from '@milkdown/kit/utils';
import { Plugin, PluginKey, TextSelection } from '@milkdown/kit/prose/state';
import { Decoration, DecorationSet } from '@milkdown/kit/prose/view';

import hljs from 'highlight.js/lib/core';
import python from 'highlight.js/lib/languages/python';
import javascript from 'highlight.js/lib/languages/javascript';
import typescript from 'highlight.js/lib/languages/typescript';
import c from 'highlight.js/lib/languages/c';
import cpp from 'highlight.js/lib/languages/cpp';
import bash from 'highlight.js/lib/languages/bash';
import json from 'highlight.js/lib/languages/json';
import xml from 'highlight.js/lib/languages/xml';
import css from 'highlight.js/lib/languages/css';
import sql from 'highlight.js/lib/languages/sql';
import rust from 'highlight.js/lib/languages/rust';
import go from 'highlight.js/lib/languages/go';
import markdownLang from 'highlight.js/lib/languages/markdown';
import yaml from 'highlight.js/lib/languages/yaml';
import java from 'highlight.js/lib/languages/java';

hljs.registerLanguage('python', python);
hljs.registerLanguage('py', python);
hljs.registerLanguage('javascript', javascript);
hljs.registerLanguage('js', javascript);
hljs.registerLanguage('typescript', typescript);
hljs.registerLanguage('ts', typescript);
hljs.registerLanguage('c', c);
hljs.registerLanguage('cpp', cpp);
hljs.registerLanguage('c++', cpp);
hljs.registerLanguage('bash', bash);
hljs.registerLanguage('sh', bash);
hljs.registerLanguage('shell', bash);
hljs.registerLanguage('json', json);
hljs.registerLanguage('html', xml);
hljs.registerLanguage('xml', xml);
hljs.registerLanguage('css', css);
hljs.registerLanguage('sql', sql);
hljs.registerLanguage('rust', rust);
hljs.registerLanguage('rs', rust);
hljs.registerLanguage('go', go);
hljs.registerLanguage('markdown', markdownLang);
hljs.registerLanguage('md', markdownLang);
hljs.registerLanguage('yaml', yaml);
hljs.registerLanguage('yml', yaml);
hljs.registerLanguage('java', java);

// O Milkdown, por padrão, grava parágrafos vazios como "<br />". Removemos esse
// plugin para que o arquivo salvo seja sempre Markdown puro.
const commonmarkPure = commonmark
  .flat(Infinity)
  .filter(
    (p) =>
      p !== remarkPreserveEmptyLinePlugin.plugin &&
      p !== remarkPreserveEmptyLinePlugin.options,
  );

const SAVE_DELAY_MS = 500;

const root = document.getElementById('editor');
const emptyState = document.getElementById('empty-state');
const slashEl = document.getElementById('slash-menu');
const toolbarEl = document.getElementById('selection-toolbar');
const toolbarButtonsEl = document.getElementById('toolbar-buttons');
const toolbarLinkBox = document.getElementById('toolbar-link-box');
const toolbarLinkInput = document.getElementById('toolbar-link-input');
const toolbarLinkApply = document.getElementById('toolbar-link-apply');

let bridge = null;        // objeto Python (QWebChannel)
let editor = null;        // instância atual do Milkdown
let docId = null;         // identificador do documento aberto (caminho do arquivo)
let dirty = false;        // há alterações ainda não enviadas ao Python?
let saveTimer = null;
let loadToken = 0;        // evita corrida entre carregamentos consecutivos

/* ------------------------------------------------------------------ */
/* Utilidades                                                          */
/* ------------------------------------------------------------------ */

function currentMarkdown() {
  if (!editor) return '';
  return editor.action(getMarkdown());
}

function isDocEmpty(doc) {
  if (doc.childCount === 0) return true;
  if (doc.childCount > 1) return false;
  const first = doc.firstChild;
  return first.type.name === 'paragraph' && first.content.size === 0;
}

function updatePlaceholder(doc) {
  root.classList.toggle('is-empty', isDocEmpty(doc));
}

function sendSave() {
  clearTimeout(saveTimer);
  saveTimer = null;
  if (!dirty || !editor || docId === null) return;
  dirty = false;
  const md = currentMarkdown();
  if (bridge) bridge.save(docId, md);
}

function scheduleSave() {
  dirty = true;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(sendSave, SAVE_DELAY_MS);
}

function callCommand(cmdKey, payload) {
  if (!editor) return false;
  return editor.action((ctx) => ctx.get(commandsCtx).call(cmdKey, payload));
}

/* ------------------------------------------------------------------ */
/* 1. Menu Slash ("/") estilo Notion                                   */
/* ------------------------------------------------------------------ */

const SLASH_ITEMS = [
  {
    id: 'h1',
    icon: 'H1',
    label: 'Título 1',
    desc: 'Cabeçalho principal da seção',
    keywords: 'h1 titulo 1 heading cabecalho grande',
    run: () => callCommand(wrapInHeadingCommand.key, 1),
  },
  {
    id: 'h2',
    icon: 'H2',
    label: 'Título 2',
    desc: 'Subtítulo de tamanho médio',
    keywords: 'h2 titulo 2 subtitulo medio',
    run: () => callCommand(wrapInHeadingCommand.key, 2),
  },
  {
    id: 'h3',
    icon: 'H3',
    label: 'Título 3',
    desc: 'Subtítulo compacto',
    keywords: 'h3 titulo 3 pequeno',
    run: () => callCommand(wrapInHeadingCommand.key, 3),
  },
  {
    id: 'bullet',
    icon: '•',
    label: 'Lista com marcadores',
    desc: 'Lista simples com pontos',
    keywords: 'ul lista marcadores bullet pontos',
    run: () => callCommand(wrapInBulletListCommand.key),
  },
  {
    id: 'ordered',
    icon: '1.',
    label: 'Lista numerada',
    desc: 'Lista ordenada com números',
    keywords: 'ol lista numerada ordered numeros',
    run: () => callCommand(wrapInOrderedListCommand.key),
  },
  {
    id: 'task',
    icon: '☑',
    label: 'Lista de tarefas',
    desc: 'Itens com caixinha clicável',
    keywords: 'todo task tarefa checklist caixa',
    run: (view) => {
      callCommand(wrapInBulletListCommand.key);
      const { state } = view;
      const $from = state.selection.$from;
      for (let d = $from.depth; d > 0; d--) {
        const node = $from.node(d);
        if (node.type.name === 'list_item') {
          const pos = $from.before(d);
          view.dispatch(
            state.tr.setNodeMarkup(pos, undefined, { ...node.attrs, checked: false }),
          );
          break;
        }
      }
    },
  },
  {
    id: 'quote',
    icon: '❝',
    label: 'Citação',
    desc: 'Destacar uma frase ou bloco',
    keywords: 'quote citacao bloco destaque',
    run: () => callCommand(wrapInBlockquoteCommand.key),
  },
  {
    id: 'code',
    icon: '<>',
    label: 'Bloco de código',
    desc: 'Código com realce de sintaxe',
    keywords: 'code codigo bloco pre python js',
    run: () => callCommand(createCodeBlockCommand.key),
  },
  {
    id: 'table',
    icon: '⊞',
    label: 'Tabela',
    desc: 'Inserir grade 3×3',
    keywords: 'table tabela grade planilha',
    run: () => callCommand(insertTableCommand.key, { row: 3, col: 3 }),
  },
  {
    id: 'hr',
    icon: '―',
    label: 'Divisor',
    desc: 'Separador horizontal entre blocos',
    keywords: 'hr divisor linha separador',
    run: () => callCommand(insertHrCommand.key),
  },
];

let slashState = {
  open: false,
  from: 0,
  to: 0,
  items: [],
  selectedIndex: 0,
  view: null,
};

function hideSlashMenu() {
  slashState.open = false;
  slashEl.hidden = true;
}

function executeSlashItem(index) {
  const item = slashState.items[index];
  const view = slashState.view;
  if (!item || !view) return;
  const { from, to } = slashState;
  hideSlashMenu();
  // Remove o "/comando" digitado antes de aplicar a transformação
  view.dispatch(view.state.tr.delete(from, to));
  item.run(view);
  view.focus();
}

function renderSlashMenu(coords) {
  slashEl.innerHTML = '';
  slashState.items.forEach((item, idx) => {
    const row = document.createElement('div');
    row.className = 'slash-item' + (idx === slashState.selectedIndex ? ' is-selected' : '');
    row.innerHTML = `
      <div class="slash-icon">${item.icon}</div>
      <div class="slash-text">
        <span class="slash-label">${item.label}</span>
        <span class="slash-desc">${item.desc}</span>
      </div>
    `;
    row.addEventListener('mouseenter', () => {
      slashState.selectedIndex = idx;
      slashEl.querySelectorAll('.slash-item').forEach((el, i) => {
        el.classList.toggle('is-selected', i === idx);
      });
    });
    row.addEventListener('mousedown', (e) => {
      e.preventDefault();
      executeSlashItem(idx);
    });
    slashEl.appendChild(row);
  });

  slashEl.hidden = false;
  const menuHeight = slashEl.offsetHeight || 240;
  const menuWidth = slashEl.offsetWidth || 248;
  let top = coords.bottom + 6;
  if (top + menuHeight > window.innerHeight - 12) {
    top = Math.max(12, coords.top - menuHeight - 6);
  }
  const left = Math.min(Math.max(12, coords.left), window.innerWidth - menuWidth - 12);
  slashEl.style.top = `${top}px`;
  slashEl.style.left = `${left}px`;

  const activeEl = slashEl.querySelector('.slash-item.is-selected');
  activeEl?.scrollIntoView({ block: 'nearest' });
}

function checkSlashState(view) {
  const { state } = view;
  const { selection } = state;
  if (!selection.empty) {
    hideSlashMenu();
    return;
  }
  const $from = selection.$from;
  const parent = $from.parent;
  if (parent.type.name !== 'paragraph') {
    hideSlashMenu();
    return;
  }
  const textBefore = parent.textBetween(0, $from.parentOffset, '\n', '\0');
  // Ativa somente quando "/" está no início do parágrafo ou precedido por espaço
  const match = /(?:^|\s)\/([a-zA-Z0-9À-ÿ_-]*)$/.exec(textBefore);
  if (!match || $from.parentOffset !== parent.content.size) {
    hideSlashMenu();
    return;
  }
  const query = match[1].toLowerCase();
  const slashOffsetInParent = textBefore.lastIndexOf('/');
  const blockStart = $from.start();
  const from = blockStart + slashOffsetInParent;
  const to = selection.from;

  const filtered = SLASH_ITEMS.filter(
    (it) =>
      !query ||
      it.label.toLowerCase().includes(query) ||
      it.keywords.includes(query),
  );
  if (filtered.length === 0) {
    hideSlashMenu();
    return;
  }

  slashState.open = true;
  slashState.from = from;
  slashState.to = to;
  slashState.items = filtered;
  slashState.selectedIndex = Math.min(slashState.selectedIndex, filtered.length - 1);
  slashState.view = view;
  renderSlashMenu(view.coordsAtPos(from));
}

const slashMenuPlugin = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-slash-menu'),
      props: {
        handleKeyDown(view, event) {
          if (!slashState.open) return false;
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            slashState.selectedIndex =
              (slashState.selectedIndex + 1) % slashState.items.length;
            renderSlashMenu(view.coordsAtPos(slashState.from));
            return true;
          }
          if (event.key === 'ArrowUp') {
            event.preventDefault();
            slashState.selectedIndex =
              (slashState.selectedIndex - 1 + slashState.items.length) %
              slashState.items.length;
            renderSlashMenu(view.coordsAtPos(slashState.from));
            return true;
          }
          if (event.key === 'Enter' || event.key === 'Tab') {
            event.preventDefault();
            executeSlashItem(slashState.selectedIndex);
            return true;
          }
          if (event.key === 'Escape') {
            event.preventDefault();
            hideSlashMenu();
            return true;
          }
          return false;
        },
      },
      view: () => ({
        update: (view) => checkSlashState(view),
        destroy: () => hideSlashMenu(),
      }),
    }),
);

/* ------------------------------------------------------------------ */
/* 2. Toolbar flutuante de seleção (Bubble Tooltip)                    */
/* ------------------------------------------------------------------ */

let activeToolbarView = null;
let editingLink = false;

function hasMarkInSelection(state, markName) {
  const markType = state.schema.marks[markName];
  if (!markType) return false;
  const { from, to, empty } = state.selection;
  if (empty) return Boolean(markType.isInSet(state.storedMarks || state.selection.$from.marks()));
  return state.doc.rangeHasMark(from, to, markType);
}

function getLinkInSelection(state) {
  const linkType = state.schema.marks.link;
  if (!linkType) return null;
  const { from, to } = state.selection;
  let foundHref = null;
  state.doc.nodesBetween(from, to, (node) => {
    const mark = linkType.isInSet(node.marks);
    if (mark) foundHref = mark.attrs.href;
  });
  return foundHref;
}

function hideSelectionToolbar() {
  editingLink = false;
  toolbarLinkBox.hidden = true;
  toolbarButtonsEl.hidden = false;
  toolbarEl.hidden = true;
}

function updateSelectionToolbar(view) {
  activeToolbarView = view;
  if (editingLink) return;
  const { state } = view;
  const { selection } = state;
  if (
    selection.empty ||
    !(selection instanceof TextSelection) ||
    selection.$from.parent.type.name === 'code_block'
  ) {
    hideSelectionToolbar();
    return;
  }

  const markMap = {
    strong: hasMarkInSelection(state, 'strong'),
    emphasis: hasMarkInSelection(state, 'emphasis'),
    strikethrough: hasMarkInSelection(state, 'strike_through'),
    code: hasMarkInSelection(state, 'inlineCode'),
    link: hasMarkInSelection(state, 'link'),
  };
  toolbarButtonsEl.querySelectorAll('button[data-cmd]').forEach((btn) => {
    btn.classList.toggle('is-active', Boolean(markMap[btn.dataset.cmd]));
  });

  toolbarLinkBox.hidden = true;
  toolbarButtonsEl.hidden = false;
  toolbarEl.hidden = false;

  const start = view.coordsAtPos(selection.from);
  const end = view.coordsAtPos(selection.to);
  const rect = toolbarEl.getBoundingClientRect();
  const top = Math.max(8, Math.min(start.top, end.top) - rect.height - 8);
  const centerX = (start.left + end.right) / 2;
  const left = Math.min(
    Math.max(12, centerX - rect.width / 2),
    window.innerWidth - rect.width - 12,
  );
  toolbarEl.style.top = `${top}px`;
  toolbarEl.style.left = `${left}px`;
}

function applyToolbarLink() {
  const view = activeToolbarView;
  if (!view) return;
  const raw = toolbarLinkInput.value.trim();
  const { state } = view;
  const linkType = state.schema.marks.link;
  const { from, to } = state.selection;
  if (linkType && from !== to) {
    let tr = state.tr.removeMark(from, to, linkType);
    if (raw) {
      const href = /^(https?:\/\/|mailto:|\/|#)/i.test(raw) ? raw : `https://${raw}`;
      tr = tr.addMark(from, to, linkType.create({ href }));
    }
    view.dispatch(tr);
  }
  editingLink = false;
  updateSelectionToolbar(view);
  view.focus();
}

toolbarButtonsEl.addEventListener('mousedown', (event) => {
  const btn = event.target.closest('button[data-cmd]');
  if (!btn || !activeToolbarView) return;
  event.preventDefault();
  const cmd = btn.dataset.cmd;
  if (cmd === 'strong') callCommand(toggleStrongCommand.key);
  else if (cmd === 'emphasis') callCommand(toggleEmphasisCommand.key);
  else if (cmd === 'strikethrough') callCommand(toggleStrikethroughCommand.key);
  else if (cmd === 'code') callCommand(toggleInlineCodeCommand.key);
  else if (cmd === 'link') {
    const existing = getLinkInSelection(activeToolbarView.state);
    if (existing) {
      const { state } = activeToolbarView;
      const linkType = state.schema.marks.link;
      activeToolbarView.dispatch(
        state.tr.removeMark(state.selection.from, state.selection.to, linkType),
      );
      updateSelectionToolbar(activeToolbarView);
      return;
    }
    editingLink = true;
    toolbarButtonsEl.hidden = true;
    toolbarLinkBox.hidden = false;
    toolbarLinkInput.value = '';
    setTimeout(() => toolbarLinkInput.focus(), 0);
    return;
  }
  updateSelectionToolbar(activeToolbarView);
});

toolbarLinkApply.addEventListener('mousedown', (event) => {
  event.preventDefault();
  applyToolbarLink();
});

toolbarLinkInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    event.preventDefault();
    applyToolbarLink();
  } else if (event.key === 'Escape') {
    event.preventDefault();
    editingLink = false;
    if (activeToolbarView) {
      updateSelectionToolbar(activeToolbarView);
      activeToolbarView.focus();
    }
  }
});

const selectionToolbarPlugin = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-selection-toolbar'),
      view: () => ({
        update: (view) => updateSelectionToolbar(view),
        destroy: () => hideSelectionToolbar(),
      }),
    }),
);

/* ------------------------------------------------------------------ */
/* 3. Syntax Highlighting em blocos de código (highlight.js)           */
/* ------------------------------------------------------------------ */

function collectHighlightNodes(node, offset, out, activeScope) {
  if (typeof node === 'string') {
    if (activeScope && node.length > 0) {
      const cls = 'hljs-' + activeScope.split('.')[0];
      out.push({ from: offset, to: offset + node.length, cls });
    }
    return offset + node.length;
  }
  const scope = node.scope || activeScope;
  let pos = offset;
  if (Array.isArray(node.children)) {
    for (const child of node.children) {
      pos = collectHighlightNodes(child, pos, out, scope);
    }
  }
  return pos;
}

function buildCodeDecorations(doc) {
  const decos = [];
  doc.descendants((node, pos) => {
    if (node.type.name !== 'code_block') return;
    const code = node.textContent;
    const rawLang = (node.attrs.language || '').trim().toLowerCase();
    const hasLang = rawLang && hljs.getLanguage(rawLang);
    if (rawLang) {
      decos.push(
        Decoration.node(pos, pos + node.nodeSize, { 'data-lang': rawLang }),
      );
    }
    if (!code) return;
    try {
      const result = hasLang
        ? hljs.highlight(code, { language: rawLang, ignoreIllegals: true })
        : hljs.highlightAuto(code);
      if (!rawLang && result.language) {
        decos.push(
          Decoration.node(pos, pos + node.nodeSize, {
            'data-lang': result.language,
          }),
        );
      }
      const rootNode = result._emitter?.rootNode;
      if (!rootNode) return;
      const tokens = [];
      collectHighlightNodes(rootNode, pos + 1, tokens, null);
      for (const tok of tokens) {
        decos.push(Decoration.inline(tok.from, tok.to, { class: tok.cls }));
      }
    } catch (_err) {
      // Ignora erros de tokenização
    }
  });
  return DecorationSet.create(doc, decos);
}

const codeHighlightKey = new PluginKey('notas-code-highlight');
const codeHighlightPlugin = $prose(
  () =>
    new Plugin({
      key: codeHighlightKey,
      state: {
        init: (_, { doc }) => buildCodeDecorations(doc),
        apply: (tr, old, _oldState, newState) =>
          tr.docChanged ? buildCodeDecorations(newState.doc) : old,
      },
      props: {
        decorations(state) {
          return codeHighlightKey.getState(state);
        },
      },
    }),
);

/* ------------------------------------------------------------------ */
/* 4. Colar e arrastar imagens (Ctrl+V / Drag & Drop -> assets/)       */
/* ------------------------------------------------------------------ */

function extractImageFiles(dataTransfer) {
  if (!dataTransfer) return [];
  const files = [];
  if (dataTransfer.items) {
    for (const item of dataTransfer.items) {
      if (item.kind === 'file' && item.type.startsWith('image/')) {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
  } else if (dataTransfer.files) {
    for (const f of dataTransfer.files) {
      if (f.type.startsWith('image/')) files.push(f);
    }
  }
  return files;
}

function sendImageToPython(file) {
  const reader = new FileReader();
  reader.onload = () => {
    if (bridge && typeof bridge.saveImage === 'function') {
      bridge.saveImage(reader.result, file.name || 'image.png');
    }
  };
  reader.readAsDataURL(file);
}

const imagePasteDropPlugin = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-image-paste-drop'),
      props: {
        handlePaste(_view, event) {
          const images = extractImageFiles(event.clipboardData);
          if (images.length === 0) return false;
          event.preventDefault();
          images.forEach(sendImageToPython);
          return true;
        },
        handleDrop(_view, event) {
          const images = extractImageFiles(event.dataTransfer);
          if (images.length === 0) return false;
          event.preventDefault();
          images.forEach(sendImageToPython);
          return true;
        },
      },
    }),
);

/* ------------------------------------------------------------------ */
/* Outros plugins ProseMirror (auto-save, checkboxes, links)           */
/* ------------------------------------------------------------------ */

// Observa mudanças no documento -> auto-save com debounce + placeholder.
const changeWatcher = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-change-watcher'),
      view: (view) => {
        updatePlaceholder(view.state.doc);
        return {
          update: (v, prevState) => {
            if (v.state.doc.eq(prevState.doc)) return;
            updatePlaceholder(v.state.doc);
            scheduleSave();
          },
        };
      },
    }),
);

// Clique na "caixinha" de itens de tarefa (- [ ] / - [x]) alterna o estado.
const taskToggle = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-task-toggle'),
      props: {
        handleDOMEvents: {
          mousedown: (view, event) => {
            const li = event.target.closest?.('li[data-item-type="task"]');
            if (!li || !view.dom.contains(li)) return false;
            const rect = li.getBoundingClientRect();
            if (event.clientX >= rect.left) return false; // clicou no texto
            const inner = view.posAtDOM(li, 0);
            const $pos = view.state.doc.resolve(inner);
            for (let d = $pos.depth; d > 0; d--) {
              const node = $pos.node(d);
              if (node.type.name === 'list_item' && node.attrs.checked != null) {
                const pos = $pos.before(d);
                view.dispatch(
                  view.state.tr.setNodeMarkup(pos, undefined, {
                    ...node.attrs,
                    checked: !node.attrs.checked,
                  }),
                );
                event.preventDefault();
                return true;
              }
            }
            return false;
          },
        },
      },
    }),
);

// Ctrl/Cmd + clique em links abre no navegador do sistema.
const linkOpener = $prose(
  () =>
    new Plugin({
      key: new PluginKey('notas-link-opener'),
      props: {
        handleDOMEvents: {
          click: (_view, event) => {
            const a = event.target.closest?.('a[href]');
            if (!a || !(event.ctrlKey || event.metaKey)) return false;
            event.preventDefault();
            if (bridge) bridge.openLink(a.getAttribute('href'));
            return true;
          },
        },
      },
    }),
);

/* ------------------------------------------------------------------ */
/* Criação / destruição do editor                                      */
/* ------------------------------------------------------------------ */

async function createEditor(markdown, editable) {
  const instance = await Editor.make()
    .config((ctx) => {
      ctx.set(rootCtx, root);
      ctx.set(defaultValueCtx, markdown);
      ctx.update(editorViewOptionsCtx, (prev) => ({
        ...prev,
        editable: () => editable,
        attributes: { spellcheck: 'false', class: 'notas-prose' },
      }));
      // Estilo de saída do Markdown: consistente e legível.
      ctx.update(remarkStringifyOptionsCtx, (prev) => ({
        ...prev,
        bullet: '-',
        emphasis: '*',
        strong: '*',
        rule: '-',
        fence: '`',
        fences: true,
        listItemIndent: 'one',
        incrementListMarker: true,
      }));
    })
    .use(commonmarkPure)
    .use(gfm)
    .use(history)
    .use(clipboard)
    .use(indent)
    .use(trailing)
    .use(cursor)
    .use(changeWatcher)
    .use(taskToggle)
    .use(linkOpener)
    .use(slashMenuPlugin)
    .use(selectionToolbarPlugin)
    .use(codeHighlightPlugin)
    .use(imagePasteDropPlugin)
    .create();
  return instance;
}

async function destroyEditor() {
  clearTimeout(saveTimer);
  saveTimer = null;
  dirty = false;
  hideSlashMenu();
  hideSelectionToolbar();
  if (editor) {
    const old = editor;
    editor = null;
    await old.destroy();
  }
  root.innerHTML = '';
}

/* ------------------------------------------------------------------ */
/* API pública usada pelo Python                                       */
/* ------------------------------------------------------------------ */

window.editorAPI = {
  /** Abre um documento. O histórico de desfazer é reiniciado. */
  async load(id, markdown, focus = false) {
    const token = ++loadToken;
    await destroyEditor();
    if (token !== loadToken) return;
    docId = id;
    emptyState.hidden = true;
    root.hidden = false;
    const instance = await createEditor(markdown || '', true);
    if (token !== loadToken) {
      await instance.destroy();
      return;
    }
    editor = instance;
    dirty = false;
    window.scrollTo(0, 0);
    if (focus) this.focus();
  },

  /** Mostra o estado vazio (nenhuma nota aberta). */
  async showEmpty(message) {
    ++loadToken;
    await destroyEditor();
    docId = null;
    root.hidden = true;
    emptyState.hidden = false;
    if (message) emptyState.querySelector('.message').textContent = message;
  },

  /**
   * Envia imediatamente alterações pendentes. Retorna {id, markdown} se havia
   * algo não salvo, ou null. Usado ao trocar de nota e ao fechar o app.
   */
  flush() {
    if (editor) {
      editor.action((ctx) => ctx.get(editorViewCtx).domObserver?.flush());
    }
    clearTimeout(saveTimer);
    saveTimer = null;
    if (!dirty || !editor || docId === null) return null;
    dirty = false;
    return { id: docId, markdown: currentMarkdown() };
  },

  /** Insere uma imagem salva pelo Python na posição atual do cursor. */
  insertImage(src, alt = '') {
    if (!editor) return;
    editor.action((ctx) => {
      const view = ctx.get(editorViewCtx);
      const { state } = view;
      const imageType = state.schema.nodes.image;
      if (!imageType) return;
      const node = imageType.create({ src, alt });
      view.dispatch(state.tr.replaceSelectionWith(node).scrollIntoView());
      view.focus();
    });
  },

  /** Atualiza o identificador (ex.: depois de renomear o arquivo). */
  setDocId(id) {
    docId = id;
  },

  focus() {
    if (!editor) return;
    editor.action((ctx) => ctx.get(editorViewCtx).focus());
  },

  setTheme(name) {
    document.documentElement.dataset.theme = name === 'dark' ? 'dark' : 'light';
  },

  /** Base para resolver caminhos relativos (imagens) a partir da pasta das notas. */
  setBaseUrl(url) {
    let base = document.querySelector('base');
    if (!base) {
      base = document.createElement('base');
      document.head.appendChild(base);
    }
    base.href = url;
  },
};

/* ------------------------------------------------------------------ */
/* Inicialização                                                       */
/* ------------------------------------------------------------------ */

function connectBridge() {
  if (typeof QWebChannel === 'undefined' || typeof qt === 'undefined') {
    // Aberto fora do app (ex.: no navegador, para depuração).
    window.editorAPI.load(null, '# Tae Notes\n\nModo de teste fora do app.\n');
    return;
  }
  new QWebChannel(qt.webChannelTransport, (channel) => {
    bridge = channel.objects.bridge;
    bridge.ready();
  });
}

window.addEventListener('scroll', () => {
  if (slashState.open && slashState.view) {
    renderSlashMenu(slashState.view.coordsAtPos(slashState.from));
  }
  if (!toolbarEl.hidden && activeToolbarView) {
    updateSelectionToolbar(activeToolbarView);
  }
});

// Salva o que estiver pendente se a página for descarregada.
window.addEventListener('beforeunload', sendSave);

connectBridge();
