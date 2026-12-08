# Tae Notes

Aplicativo desktop minimalista em **Python + PySide6** para anotações em Markdown (`.md`), inspirado na experiência limpa do **Notion** e do **Typora**.

## Principais Recursos

### 1. Experiência de Escrita no Editor
- **Editor Markdown WYSIWYG / Live Preview local (`QWebEngineView` + Milkdown)**:
  - Empacotado localmente em `mdnotes/web/editor.js` (100% offline, sem CDN em tempo de execução).
  - Formatação instantânea ao digitar `# Título`, `## Subtítulo`, listas `- `, listas de tarefas `- [ ] `, `**negrito**`, `*itálico*`, `` `código` ``, blocos ```` ``` ````, citações `>` e tabelas GFM.
- **Modo Código-Fonte Markdown Puro (`Ctrl+/`)**:
  - Alterne instantaneamente entre o editor visual WYSIWYG e a edição do código Markdown bruto, mantendo sincronização automática.
- **Menu `/` (Slash Commands) estilo Notion**:
  - Digite `/` no início de uma linha para abrir o menu flutuante com filtro em tempo real e navegação pelas setas (`Título 1/2/3`, `Lista com marcadores`, `Lista numerada`, `Lista de tarefas`, `Citação`, `Bloco de código`, `Tabela`, `Divisor`).
- **Toolbar flutuante ao selecionar texto (Bubble Tooltip)**:
  - Selecione qualquer trecho de texto para aplicar **Negrito** (`Ctrl+B`), *Itálico* (`Ctrl+I`), ~~Tachado~~, `Código inline` (`Ctrl+E`) ou inserir/editar/remover **Link** (`Ctrl+K`).
- **Links internos entre notas (`.md`)**:
  - Links locais para outras notas (ex.: `[Ideias](ideias.md)` ou `[Projeto](subpasta/projeto.md)`) abrem diretamente dentro do **Tae Notes** com `Ctrl+Clique` (e oferecem criar a nota caso ela ainda não exista).
- **Syntax Highlighting com cache incremental e controles interativos**:
  - Realce automático de sintaxe (`highlight.js`) com seletor interativo de linguagem e botão **Copiar** no topo de cada bloco de código (Python, C/C++, JavaScript/TypeScript, Bash, JSON, HTML/CSS, SQL, Rust, Go, YAML, Java, Markdown e Texto puro).
- **Barra flutuante para Tabelas GFM**:
  - Ao posicionar o cursor em uma tabela, controles flutuantes permitem adicionar/remover linhas e colunas, alinhar colunas (esquerda, centro, direita) ou excluir a tabela.
- **Colar, arrastar e gerenciar imagens (`Ctrl+V` / Drag & Drop)**:
  - Cole prints da área de transferência ou arraste imagens para o editor: o arquivo é salvo automaticamente na subpasta `assets/` e referenciado como Markdown puro (`![imagem](assets/img-....png)`).
  - Inclui utilitário para **Limpar imagens órfãs (`assets/`)** que não estejam mais referenciadas por nenhuma nota.

### 2. Organização, Navegação e Exportação
- **Busca instantânea (`Ctrl+P` e `Ctrl+F`)**:
  - **`Ctrl+P`**: filtra notas e subpastas na barra lateral em tempo real (com *debounce* e cache em memória por `mtime`) tanto pelo **nome** quanto pelo **conteúdo interno dos arquivos `.md`**.
  - **`Ctrl+F`**: barra de busca local no topo do editor para localizar termos dentro da nota aberta (`Enter` próximo, `Shift+Enter` anterior, `Esc` fechar).
- **Árvore de diretórios com Drag & Drop**:
  - Organize notas em subpastas expansíveis, arraste notas e pastas entre diretórios diretamente pela árvore lateral (migrando automaticamente as imagens locais de `assets/`), crie novas pastas (`Ctrl+Shift+N`), renomeie (`F2` ou duplo-clique) e exclua enviando para a lixeira do sistema.
- **Ordenação e Destaque Global de Notas Fixadas**:
  - Alterne entre ordenação **A–Z** e **Modificadas recentemente** pelo cabeçalho da barra lateral.
  - Fixe notas importantes no topo absoluto da árvore (**Fixar no topo**).
- **Sumário de Cabeçalhos (`Ctrl+Shift+O`) e Contador de Palavras**:
  - Navegue rapidamente por qualquer seção (`H1`–`H6`) da nota aberta pelo botão de sumário na barra superior e acompanhe a contagem de palavras, tempo estimado de leitura e status de salvamento (`Salvo` / `Editando…`).
- **Exportação para PDF e HTML (`Ctrl+Shift+E`)**:
  - Exporte qualquer nota para **PDF** ou **HTML** preservando a tipografia limpa do editor.
- **Barra Lateral Direita — Timer Pomodoro e Lista de Tarefas (`Ctrl+Shift+\` / `Ctrl+Alt+B`)**:
  - **Timer Pomodoro**: modos de **Foco** (25 min), **Pausa curta** (5 min) e **Pausa longa** (15 min a cada 4 ciclos), ajuste rápido de duração (`-` / `+`), barra de progresso, contador de ciclos concluídos e controles de iniciar/pausar, reiniciar e pular etapa.
  - **Lista de Tarefas persistente (`Ctrl+Shift+T`)**: adicione tarefas rapidamente, marque como concluídas, edite inline com duplo-clique ou `F2`, reordene e limpe tarefas concluídas com salvamento automático.
- **Aba de Calendário com Tarefas por Dia (`Ctrl+1` / `Ctrl+2` / `Ctrl+Shift+C`)**:
  - Alterne entre **Notas** e **Calendário** diretamente pela barra superior.
  - Navegue entre meses, volte para **Hoje**, clique ou dê duplo-clique em qualquer dia para marcar tarefas, conclua, edite inline, reagende para outras datas ou agende tarefas existentes da barra lateral — tudo sincronizado em tempo real com a Lista de Tarefas e adaptado aos temas Claro e Escuro.
- **Cadernos de Desenho à Mão Livre e Anotação de PDFs (`.taedraw`, `Ctrl+Shift+D`)**:
  - Crie cadernos vetoriais diretamente na barra lateral (**Novo desenho**) ou importe PDFs para anotar, integrados à mesma árvore de pastas, busca por nome, fixação e breadcrumb superior.
  - **Canvas vetorial com suporte à mesa digitalizadora (`QGraphicsView` + `QOpenGLWidget`)**: suporte a modo paginado (A4/PDF com painel retrátil de miniaturas/sumário, salto direto via `Ctrl+G` e busca de texto em PDF via `Ctrl+F`) e modo tela infinita com minimapa, captura de pressão da caneta (`QTabletEvent`) e fallback para mouse.
  - **Barra flutuante minimalista com atalhos rápidos**: Caneta (`P` ou `B`), Borracha de traço (`E`), Laço (`L`), Ponteira laser (`K`), Mão (`H` ou segurar `Espaço`), Selecionar imagem (`V`), Abrir/fechar espaço (`I`), 6 slots de cor personalizáveis (`1`–`6`), desfazer/refazer (`Ctrl+Z` / `Ctrl+Y`), zoom (`Ctrl + Scroll` / `Ctrl+0`) e auto-save em JSON com debounce.

### 3. Auto-save, Monitoramento Externo, Temas e Linux
- **Auto-save atômico + recarregamento externo**:
  - *Debounce* de 500 ms + `flush()` imediato ao trocar de nota ou fechar a janela.
  - Detecta alterações feitas por programas externos (ex.: `git`, Syncthing) na nota aberta e recarrega automaticamente.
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

### Executar os Testes Automatizados

```bash
python -m unittest discover -s tests -v
```

## Atalhos de Teclado

### Editor e Navegação Geral

| Atalho | Ação |
| --- | --- |
| `/` (no editor) | Abrir menu Slash de blocos e comandos |
| `Ctrl+N` | Nova nota (na pasta atual ou subpasta selecionada) |
| `Ctrl+Shift+D` | Novo caderno de desenho à mão livre (`.taedraw`) |
| `Ctrl+Shift+N` | Nova subpasta |
| `Ctrl+P` | Buscar notas por título ou conteúdo |
| `Ctrl+F` | Buscar texto dentro da nota aberta ou no PDF do canvas |
| `Ctrl+Shift+O` | Abrir sumário (Outline) de cabeçalhos da nota |
| `Ctrl+/` | Alternar entre editor WYSIWYG e modo Markdown puro |
| `Ctrl+Shift+E` | Exportar nota ou caderno atual como PDF |
| `Ctrl+B` / `Ctrl+I` / `Ctrl+E` | Negrito / Itálico / Código inline |
| `Ctrl+K` | Inserir ou editar link no texto selecionado |
| `Ctrl+O` | Escolher pasta raiz de notas |
| `Ctrl+S` | Forçar salvamento imediato |
| `F2` / Duplo-clique | Renomear nota, desenho, subpasta ou tarefa selecionada |
| `Delete` | Excluir nota, desenho, subpasta ou tarefa selecionada |
| `Ctrl+\` ou `Ctrl+Shift+B` | Mostrar / ocultar barra lateral esquerda |
| `Ctrl+Shift+\` ou `Ctrl+Alt+B` | Mostrar / ocultar barra lateral direita (Pomodoro e Tarefas) |
| `Ctrl+Shift+T` | Focar campo de nova tarefa na barra lateral direita |
| `Ctrl+1` / `Ctrl+2` | Alternar para a aba **Notas** ou **Calendário** |
| `Ctrl+Shift+C` | Alternar entre as abas **Notas** e **Calendário** |
| `Ctrl+Shift+L` | Alternar entre Tema Claro e Tema Escuro |
| `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Ajustar zoom do editor ou canvas |
| `Ctrl+Clique` em link | Abrir nota interna (`.md`) ou link externo no navegador |

### Canvas de Desenho e PDFs (`.taedraw`)

> Os atalhos de tecla única funcionam automaticamente no canvas e são ignorados enquanto um campo de texto (como `Ctrl+G` ou `Ctrl+F`) estiver com foco.

| Atalho | Ação |
| --- | --- |
| `P` ou `B` | Selecionar ferramenta **Caneta** |
| `E` | Selecionar ferramenta **Borracha de traço** |
| `L` | Selecionar ferramenta **Laço** (selecionar, mover e editar traços) |
| `K` | Selecionar **Ponteira laser** (rastro luminoso temporário) |
| `H` | Selecionar ferramenta **Mão** (arrastar a tela) |
| `V` | Selecionar ferramenta **Selecionar / mover imagens** |
| `I` | Selecionar ferramenta **Abrir / fechar espaço vertical** |
| `1` – `6` | Alternar rapidamente entre os **6 slots de cor** da paleta |
| `Espaço + Arrastar` / `Botão do meio` | Mover (pan) o canvas temporariamente |
| `Ctrl + Scroll` / `Ctrl+0` | Zoom suave / resetar visualização da página |
| `Ctrl+G` | Ir diretamente para uma página específica |
| `Ctrl+F` | Buscar texto no PDF aberto (com destaques e navegação `Enter` / `Shift+Enter`) |
| `Ctrl+Z` / `Ctrl+Y` (`Ctrl+Shift+Z`) | Desfazer / refazer ações no canvas |
| `Ctrl+C` / `Ctrl+D` / `Ctrl+V` | Copiar / duplicar seleção ou colar imagem da área de transferência |
| `Delete` / `Esc` | Excluir seleção atual / cancelar seleção ou ferramenta ativa |
