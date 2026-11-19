# Tae Notes

Aplicativo desktop minimalista em **Python + PySide6** para anotações em Markdown (`.md`), inspirado na experiência limpa do **Notion** e do **Typora**.

## Principais Recursos

### 1. Experiência de Escrita no Editor
- **Editor Markdown WYSIWYG / Live Preview local (`QWebEngineView` + Milkdown)**:
  - Empacotado localmente em `mdnotes/web/editor.js` (100% offline, sem CDN em tempo de execução).
  - Formatação instantânea ao digitar `# Título`, `## Subtítulo`, listas `- `, listas de tarefas `- [ ] `, `**negrito**`, `*itálico*`, `` `código` ``, blocos ```` ``` ````, citações `>` e tabelas GFM.
- **Menu `/` (Slash Commands) estilo Notion**:
  - Digite `/` no início de uma linha para abrir o menu flutuante com filtro em tempo real e navegação pelas setas (`Título 1/2/3`, `Lista com marcadores`, `Lista numerada`, `Lista de tarefas`, `Citação`, `Bloco de código`, `Tabela`, `Divisor`).
- **Toolbar flutuante ao selecionar texto (Bubble Tooltip)**:
  - Selecione qualquer trecho de texto para aplicar **Negrito**, *Itálico*, ~~Tachado~~, `Código inline` ou inserir/remover **Link**.
- **Syntax Highlighting em blocos de código**:
  - Realce automático de sintaxe (`highlight.js`) com badge da linguagem no canto superior direito para Python, C/C++, JavaScript/TypeScript, Bash, JSON, HTML/CSS, SQL, Rust, Go, YAML, Java e Markdown.
- **Colar e arrastar imagens (`Ctrl+V` / Drag & Drop)**:
  - Cole prints da área de transferência ou arraste imagens para o editor: o arquivo é salvo automaticamente na subpasta `assets/` e referenciado como Markdown puro (`![imagem](assets/img-....png)`).

### 2. Organização e Navegação
- **Busca instantânea (`Ctrl+P` e `Ctrl+F`)**:
  - **`Ctrl+P`**: filtra notas e subpastas na barra lateral em tempo real tanto pelo **nome** quanto pelo **conteúdo interno dos arquivos `.md`**.
  - **`Ctrl+F`**: barra de busca local no topo do editor para localizar termos dentro da nota aberta (`Enter` próximo, `Shift+Enter` anterior, `Esc` fechar).
- **Árvore de diretórios e subpastas**:
  - Organize notas em subpastas expansíveis, crie novas pastas (`Ctrl+Shift+N` ou botão de nova subpasta), renomeie (`F2` ou duplo-clique) e exclua enviando para a lixeira do sistema.
- **Ordenação e Notas Fixadas**:
  - Alterne entre ordenação **A–Z** e **Modificadas recentemente** pelo botão no cabeçalho da barra lateral.
  - Fixe notas importantes no topo pelo menu de contexto (**Fixar no topo**).

### 3. Auto-save, Temas e Empacotamento Linux
- **Auto-save silencioso e atômico**: debounce de 500 ms + `flush()` imediato ao trocar de nota ou fechar a janela.
- **Temas Claro e Escuro**: alternância instantânea pelo rodapé da barra lateral ou `Ctrl+Shift+L`.
- **Integração com o Linux (`.desktop` + `pyproject.toml`)**:
  - Instale o atalho e o ícone SVG diretamente no seu launcher (Rofi / Wofi / GNOME / KDE) com `python main.py --install-desktop`.

## Requisitos

No Arch Linux:

```bash
sudo pacman -S pyside6 qt6-webengine
```

## Como Executar

```bash
python main.py
```

Você também pode abrir uma pasta ou um arquivo `.md` específico pela linha de comando:

```bash
python main.py ~/Notas
python main.py ~/Notas/ideias.md
```

### Instalar no menu de aplicativos do Linux (`.desktop`)

```bash
python main.py --install-desktop
```

Para remover o atalho do sistema:

```bash
python main.py --uninstall-desktop
```

## Atalhos de Teclado

| Atalho | Ação |
| --- | --- |
| `/` (no editor) | Abrir menu Slash de blocos e comandos |
| `Ctrl+N` | Nova nota (na pasta atual ou subpasta selecionada) |
| `Ctrl+Shift+N` | Nova subpasta |
| `Ctrl+P` | Buscar notas por título ou conteúdo |
| `Ctrl+F` | Buscar texto dentro da nota aberta |
| `Ctrl+O` | Escolher pasta raiz de notas |
| `Ctrl+S` | Forçar salvamento imediato |
| `F2` / Duplo-clique | Renomear nota ou subpasta selecionada |
| `Delete` | Excluir nota ou subpasta selecionada (move para a lixeira) |
| `Ctrl+\` ou `Ctrl+Shift+B` | Mostrar / ocultar barra lateral |
| `Ctrl+Shift+L` | Alternar entre Tema Claro e Tema Escuro |
| `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Ajustar zoom do editor |
| `Ctrl+Clique` em link | Abrir link no navegador padrão |
