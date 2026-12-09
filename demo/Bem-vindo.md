# Bem-vindo ao Tae Notes

Este é o caderno de demonstração do **Tae Notes v1.0.0** — um aplicativo desktop minimalista e ==100% offline== para anotações em Markdown, cadernos vetoriais à mão livre, anotação de PDFs e flashcards com repetição espaçada (SM-2).

> Dica: você pode abrir esta pasta a qualquer momento executando `python main.py demo`.

---

## Formatação e Recursos do Editor

- **Negrito** (`Ctrl+B`), *Itálico* (`Ctrl+I`), ~~Tachado~~ e `código inline` (`Ctrl+E`).
- ==Grifo de destaque== com `==texto==` ou pelo atalho `Ctrl+Shift+H` e pelo botão na barra flutuante de seleção.
- Digite `/` no início de uma linha para abrir o **Menu Slash** (títulos, listas, tarefas, tabelas, blocos de código e divisores).
- Alterne entre o editor visual e o Markdown puro com `Ctrl+/` — ==a posição aproximada do cursor e do scroll é preservada==.

### Lista de Tarefas de Exemplo

- [x] Abrir a pasta `demo/` no Tae Notes
- [x] Explorar o grifo `==destaque==` no modo Claro e no modo Escuro (`Ctrl+Shift+L`)
- [ ] Abrir o caderno vetorial [Rascunho](Rascunho.taedraw) na barra lateral
- [ ] Testar a aba de **Flashcards** (`Ctrl+3`) e o **Calendário** (`Ctrl+2`)

### Bloco de Código com Syntax Highlighting

```python
def estudar_com_foco(tema: str, minutos: int = 25) -> str:
    """Exemplo de bloco de código com destaque de sintaxe local."""
    return f"Pomodoro iniciado em {tema} por {minutos} min!"

print(estudar_com_foco("Algoritmos"))
```

---

## Atalhos Principais

| Atalho | Ação |
| --- | --- |
| `Ctrl+1` / `Ctrl+2` / `Ctrl+3` | Alternar entre **Notas**, **Calendário** e **Flashcards** |
| `Ctrl+N` / `Ctrl+Shift+D` | Nova nota Markdown (`.md`) / Novo caderno de desenho (`.taedraw`) |
| `Ctrl+Shift+H` | Aplicar ou remover ==grifo de destaque== (`==texto==`) |
| `Ctrl+/` | Alternar entre editor visual WYSIWYG e modo código-fonte |
| `Ctrl+P` / `Ctrl+F` | Buscar notas na pasta / Buscar texto na nota ou PDF |
| `Ctrl+Shift+O` | Abrir Sumário (Outline) de cabeçalhos |
| `Ctrl+Shift+E` | Exportar nota ou caderno anotado para PDF |
| `Ctrl+Shift+L` | Alternar entre Tema Claro e Tema Escuro |
| `Ctrl+Shift+\` | Mostrar ou ocultar a barra lateral direita (Pomodoro, Tarefas e Calculadora) |
