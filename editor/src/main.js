/*
 * Editor Markdown WYSIWYG do app Notas.
 *
 * Usa Milkdown (ProseMirror + remark): o documento é exibido já formatado
 * (títulos, listas, negrito...) enquanto o conteúdo continua sendo lido e
 * serializado como Markdown puro.
 *
 * Comunicação com o Python:
 *   - Python -> JS: chamadas a `window.editorAPI.*` via runJavaScript.
 *   - JS -> Python: objeto `bridge` exposto pelo QWebChannel.
 */
import {
  Editor,
  rootCtx,
  defaultValueCtx,
  editorViewCtx,
  editorViewOptionsCtx,
  remarkStringifyOptionsCtx,
} from '@milkdown/kit/core';
import { commonmark, remarkPreserveEmptyLinePlugin } from '@milkdown/kit/preset/commonmark';

// O Milkdown, por padrão, grava parágrafos vazios como "<br />". Removemos esse
// plugin para que o arquivo salvo seja sempre Markdown puro.
const commonmarkPure = commonmark
  .flat(Infinity)
  .filter(
    (p) => p !== remarkPreserveEmptyLinePlugin.plugin && p !== remarkPreserveEmptyLinePlugin.options,
  );
import { gfm } from '@milkdown/kit/preset/gfm';
import { history } from '@milkdown/kit/plugin/history';
import { clipboard } from '@milkdown/kit/plugin/clipboard';
import { indent } from '@milkdown/kit/plugin/indent';
import { trailing } from '@milkdown/kit/plugin/trailing';
import { cursor } from '@milkdown/kit/plugin/cursor';
import { $prose, getMarkdown } from '@milkdown/kit/utils';
import { Plugin, PluginKey } from '@milkdown/kit/prose/state';

const SAVE_DELAY_MS = 500;

const root = document.getElementById('editor');
const emptyState = document.getElementById('empty-state');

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

/* ------------------------------------------------------------------ */
/* Plugins ProseMirror próprios                                        */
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
    .create();
  return instance;
}

async function destroyEditor() {
  clearTimeout(saveTimer);
  saveTimer = null;
  dirty = false;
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
    window.editorAPI.load(null, '# Notas\n\nModo de teste fora do app.\n');
    return;
  }
  new QWebChannel(qt.webChannelTransport, (channel) => {
    bridge = channel.objects.bridge;
    bridge.ready();
  });
}

// Salva o que estiver pendente se a página for descarregada.
window.addEventListener('beforeunload', sendSave);

connectBridge();
