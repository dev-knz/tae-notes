/*
 * Extensão de marca-texto / grifo (==texto==) para o Milkdown.
 *
 * Implementa:
 * - Tokenizer micromark para a sintaxe ==texto== (suportando aninhamento com
 *   negrito, itálico, tachado e links, sem interferir com '=' isolado ou '===').
 * - Conversão mdast fromMarkdown / toMarkdown preservando Markdown puro (sem HTML cru).
 * - Mark schema ProseMirror (<mark>), comando toggle e input rule ao digitar ==texto==.
 */
import { splice } from 'micromark-util-chunked';
import { classifyCharacter } from 'micromark-util-classify-character';
import { resolveAll } from 'micromark-util-resolve-all';
import { markRule } from '@milkdown/kit/prose';
import { toggleMark } from '@milkdown/kit/prose/commands';
import {
  $command,
  $inputRule,
  $markAttr,
  $markSchema,
  $remark,
} from '@milkdown/kit/utils';

const EQUALS_CODE = 61; // '='

const CONSTRUCTS_WITHOUT_HIGHLIGHT = [
  'autolink',
  'destinationLiteral',
  'destinationRaw',
  'reference',
  'titleQuote',
  'titleApostrophe',
];

export function highlightSyntax() {
  const tokenizer = {
    name: 'highlight',
    tokenize: tokenizeHighlight,
    resolveAll: resolveAllHighlight,
  };

  return {
    text: {
      [EQUALS_CODE]: tokenizer,
    },
    insideSpan: {
      null: [tokenizer],
    },
    attentionMarkers: {
      null: [EQUALS_CODE],
    },
  };

  function resolveAllHighlight(events, context) {
    let index = -1;

    while (++index < events.length) {
      if (
        events[index][0] === 'enter' &&
        events[index][1].type === 'highlightSequenceTemporary' &&
        events[index][1]._close
      ) {
        let open = index;

        while (open--) {
          if (
            events[open][0] === 'exit' &&
            events[open][1].type === 'highlightSequenceTemporary' &&
            events[open][1]._open &&
            events[index][1].end.offset - events[index][1].start.offset ===
              events[open][1].end.offset - events[open][1].start.offset
          ) {
            events[index][1].type = 'highlightSequence';
            events[open][1].type = 'highlightSequence';

            const highlight = {
              type: 'highlight',
              start: Object.assign({}, events[open][1].start),
              end: Object.assign({}, events[index][1].end),
            };

            const text = {
              type: 'highlightText',
              start: Object.assign({}, events[open][1].end),
              end: Object.assign({}, events[index][1].start),
            };

            const nextEvents = [
              ['enter', highlight, context],
              ['enter', events[open][1], context],
              ['exit', events[open][1], context],
              ['enter', text, context],
            ];

            const insideSpan = context.parser.constructs.insideSpan.null;
            if (insideSpan) {
              splice(
                nextEvents,
                nextEvents.length,
                0,
                resolveAll(insideSpan, events.slice(open + 1, index), context),
              );
            }

            splice(nextEvents, nextEvents.length, 0, [
              ['exit', text, context],
              ['enter', events[index][1], context],
              ['exit', events[index][1], context],
              ['exit', highlight, context],
            ]);

            splice(events, open - 1, index - open + 3, nextEvents);
            index = open + nextEvents.length - 2;
            break;
          }
        }
      }
    }

    index = -1;
    while (++index < events.length) {
      if (events[index][1].type === 'highlightSequenceTemporary') {
        events[index][1].type = 'data';
      }
    }

    return events;
  }

  function tokenizeHighlight(effects, ok, nok) {
    const previous = this.previous;
    const events = this.events;
    let size = 0;

    return start;

    function start(code) {
      if (
        previous === EQUALS_CODE &&
        events[events.length - 1]?.[1]?.type !== 'characterEscape'
      ) {
        return nok(code);
      }
      effects.enter('highlightSequenceTemporary');
      return more(code);
    }

    function more(code) {
      const before = classifyCharacter(previous);
      if (code === EQUALS_CODE) {
        // Rejeita sequências de 3+ '=' (ex.: === ou setext heading)
        if (size > 1) return nok(code);
        effects.consume(code);
        size++;
        return more;
      }
      // Exige exatamente '==' (não interfere com '=' simples)
      if (size !== 2) return nok(code);

      const token = effects.exit('highlightSequenceTemporary');
      const after = classifyCharacter(code);
      token._open = !after || (after === 2 && Boolean(before));
      token._close = !before || (before === 2 && Boolean(after));
      return ok(code);
    }
  }
}

export function highlightFromMarkdown() {
  return {
    canContainEols: ['highlight'],
    enter: {
      highlight(token) {
        this.enter({ type: 'highlight', children: [], position: undefined }, token);
      },
    },
    exit: {
      highlight(token) {
        this.exit(token);
      },
    },
  };
}

function handleHighlight(node, _, state, info) {
  const tracker = state.createTracker(info);
  const exit = state.enter('highlight');
  let value = tracker.move('==');
  value += state.containerPhrasing(node, {
    ...tracker.current(),
    before: value,
    after: '=',
  });
  value += tracker.move('==');
  exit();
  return value;
}

handleHighlight.peek = () => '=';

export function highlightToMarkdown() {
  return {
    handlers: {
      highlight: handleHighlight,
    },
    unsafe: [
      {
        character: '=',
        after: '=',
        inConstruct: 'phrasing',
        notInConstruct: CONSTRUCTS_WITHOUT_HIGHLIGHT,
      },
    ],
  };
}

export function remarkHighlight() {
  const data = this.data();
  const micromarkExtensions =
    data.micromarkExtensions || (data.micromarkExtensions = []);
  const fromMarkdownExtensions =
    data.fromMarkdownExtensions || (data.fromMarkdownExtensions = []);
  const toMarkdownExtensions =
    data.toMarkdownExtensions || (data.toMarkdownExtensions = []);

  micromarkExtensions.push(highlightSyntax());
  fromMarkdownExtensions.push(highlightFromMarkdown());
  toMarkdownExtensions.push(highlightToMarkdown());
}

export const remarkHighlightPlugin = $remark(
  'remarkHighlight',
  () => remarkHighlight,
);

export const highlightAttr = $markAttr('highlight');

export const highlightSchema = $markSchema('highlight', (ctx) => ({
  parseDOM: [{ tag: 'mark' }],
  toDOM: (mark) => ['mark', ctx.get(highlightAttr.key)(mark)],
  parseMarkdown: {
    match: (node) => node.type === 'highlight',
    runner: (state, node, markType) => {
      state.openMark(markType);
      state.next(node.children);
      state.closeMark(markType);
    },
  },
  toMarkdown: {
    match: (mark) => mark.type.name === 'highlight',
    runner: (state, mark) => {
      state.withMark(mark, 'highlight');
    },
  },
}));

export const toggleHighlightCommand = $command(
  'ToggleHighlight',
  (ctx) => () => toggleMark(highlightSchema.type(ctx)),
);

export const highlightInputRule = $inputRule((ctx) =>
  markRule(
    /(?<![\w=])(==)([^=\s](?:[^=]*?[^=\s])?)\1(?!=)$/,
    highlightSchema.type(ctx),
  ),
);

export const highlightPlugin = [
  remarkHighlightPlugin,
  highlightAttr,
  highlightSchema,
  toggleHighlightCommand,
  highlightInputRule,
].flat();
