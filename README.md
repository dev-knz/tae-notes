# Tae Notes

Aplicativo desktop minimalista em **Python + PySide6** para anotações em Markdown (`.md`), inspirado na experiência limpa do **Notion** e do **Typora**.

## Principais Recursos

- **Janela dividida (`QSplitter`) com barra lateral retrátil**:
  - Escolha qualquer pasta local para armazenar seus arquivos `.md`.
  - Crie (`+ Nova nota` ou `Ctrl+N`), renomeie (botão de lápis, duplo-clique, menu de contexto ou `F2`) e exclua (botão de lixeira, menu de contexto ou `Del` — enviando para a lixeira do sistema).
  - Oculte/exiba a barra lateral com animação suave pelo botão no topo ou com `Ctrl+\`.
  - Monitoramento automático da pasta (`QFileSystemWatcher`) para refletir alterações externas.
- **Editor Markdown WYSIWYG / Live Preview local (`QWebEngineView` + Milkdown)**:
  - Empacotado localmente em `mdnotes/web/editor.js` (funciona 100% offline, sem depender de CDN em tempo de execução).
  - Formatação instantânea ao digitar `# Título`, `## Subtítulo`, listas `- `, listas de tarefas `- [ ] `, `**negrito**`, `*itálico*`, `` `código` ``, blocos ```` ``` ````, citações `>` e tabelas GFM, ocultando os símbolos de marcação na visualização.
  - Leitura e gravação sempre em **Markdown puro (`.md`)** no disco.
- **Auto-save silencioso e atômico**:
  - Salva automaticamente após uma breve pausa na digitação (debounce de 500 ms).
  - Executa `flush` imediato ao trocar de nota, trocar de pasta ou fechar a janela, com escrita atômica via arquivo temporário + `os.replace`.
- **Visual minimalista e Temas Claro / Escuro**:
  - Botão na barra lateral (ou `Ctrl+Shift+L`) para alternar entre **Tema Claro** (off-white `#fbfbfa`, texto `#37352f`) e **Tema Escuro** (grafite `#1f1f1f`, texto `#d6d6d3`).
  - Tipografia confortável para leitura (`Inter` / sans-serif limpa para texto e `JetBrains Mono` / monoespaçada para código) com largura máxima de linha centralizada (`720px`).

## Requisitos

No Arch Linux (já instalados):

```bash
sudo pacman -S pyside6 qt6-webengine
```

## Como Executar

```bash
python main.py
```

Ou como módulo:

```bash
python -m mdnotes.app
```

## Atalhos de Teclado

| Atalho | Ação |
| --- | --- |
| `Ctrl+N` | Nova nota |
| `Ctrl+O` | Escolher pasta de notas |
| `Ctrl+S` | Forçar salvamento imediato |
| `F2` / Duplo-clique | Renomear nota selecionada |
| `Delete` | Excluir nota selecionada (move para a lixeira) |
| `Ctrl+\` ou `Ctrl+Shift+B` | Mostrar / ocultar barra lateral |
| `Ctrl+Shift+L` | Alternar entre Tema Claro e Tema Escuro |
| `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Ajustar zoom do editor |
| `Ctrl+Clique` em link | Abrir link no navegador padrão |

## Estrutura do Projeto

```text
mdnotes/
├── main.py              # Ponto de entrada rápido (python main.py)
├── mdnotes/
│   ├── app.py           # Inicialização do QApplication e configurações globais
│   ├── window.py        # MainWindow (QSplitter, animação da barra lateral, atalhos, auto-save)
│   ├── sidebar.py       # Barra lateral (pasta, + Nova nota, renomear, excluir, tema)
│   ├── editor.py        # EditorView (QWebEngineView + ponte QWebChannel)
│   ├── storage.py       # Leitura/escrita atômica de .md, ordenação natural e lixeira
│   ├── theme.py         # Paletas e QSS dos temas Claro e Escuro
│   ├── icons.py         # Ícones SVG minimalistas recoloridos dinamicamente
│   └── web/             # Página e bundle local do editor Milkdown
│       ├── index.html
│       ├── editor.css
│       └── editor.js
└── editor/              # Código-fonte JS do bundle Milkdown (esbuild)
    ├── package.json
    └── src/main.js
```

Para reconstruir o bundle JavaScript do editor (opcional, pois `mdnotes/web/editor.js` já está incluído):

```bash
npm --prefix editor run build
```
