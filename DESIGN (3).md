# Verilog Copilot - Design

Theme: Black and cyan (dark only)
Layout: Three pane workbench (Files | Editor + Waveform | Copilot)

## 1. Colors

| Token | Hex | Use |
|---|---|---|
| `--bg` | `#000000` | App background |
| `--panel` | `#0a0a0a` | Panels, cards |
| `--panel-raised` | `#111111` | Hover, active tab, input background |
| `--border` | `#222222` | Panel borders, dividers |
| `--border-strong` | `#333333` | Focus-less hover borders |
| `--text` | `#e5e5e5` | Main text |
| `--text-muted` | `#8a8a8a` | Labels, hints, line numbers |
| `--accent` | `#22d3ee` | Primary accent: buttons, active items, keywords, links |
| `--accent-2` | `#a3e635` | Waveforms, success, passed checks |
| `--on-accent` | `#000000` | Text on accent buttons |
| `--warning` | `#fbbf24` | Lint warnings |
| `--error` | `#f87171` | Syntax errors, failed checks |

Rules:
- Only one accent per area. Cyan is for actions and selection, lime is for signals and success.
- Never put text on cyan or lime except black (`--on-accent`).
- Warning and error colors are only for lint and compile results.

## 2. Syntax highlighting (Verilog)

| Element | Color |
|---|---|
| Keywords (`module`, `always`, `assign`, `wire`, `reg`) | `#22d3ee` |
| Numbers and bit literals (`4'b1010`) | `#a3e635` |
| Strings and `$display` system tasks | `#fbbf24` |
| Comments | `#6b6b6b` |
| Identifiers | `#e5e5e5` |
| Operators and punctuation | `#8a8a8a` |

## 3. Typography

- UI font: Inter, system sans-serif fallback
- Code font: JetBrains Mono, Fira Code, monospace fallback
- Sizes: 12px labels, 13px UI text, 14px code, 16px panel titles
- Weights: 400 normal, 500 titles only
- Sentence case everywhere

## 4. Layout

```
+---------------------------------------------------------+
| Top bar: project name | Run lint | Simulate | Settings  |
+--------+------------------------------------+-----------+
| Files  | Editor (tabs, code)                | Copilot   |
|        |                                    | chat      |
|        +------------------------------------+           |
|        | Waveform / Console (tabs)          |           |
+--------+------------------------------------+-----------+
| Status bar: file | line:col | lint count | sim status   |
+---------------------------------------------------------+
```

| Pane | Width / height |
|---|---|
| Files | 220px wide, collapsible |
| Editor | Fills remaining width, 65% of center height |
| Waveform / Console | 35% of center height, draggable divider |
| Copilot | 340px wide, collapsible |
| Top bar | 44px high |
| Status bar | 24px high |

## 5. Components

Buttons
- Primary: cyan background, black text, 6px radius (one per view, "Simulate")
- Secondary: transparent, 1px `--border`, text `--text`, hover `--panel-raised`
- Ghost: no border, muted text, hover `--panel-raised`

Panels
- Background `--panel`, 1px `--border`, 8px radius, 12px padding
- Panel title: 12px, muted, sentence case

Tabs
- Inactive: muted text
- Active: `--text` with a 2px cyan underline

File tree
- Row height 28px
- Selected row: `--panel-raised` with cyan 2px left bar
- Icons: outline style only

Editor
- Line numbers in `--text-muted`
- Current line background `#0f0f0f`
- Error squiggle red, warning squiggle amber
- Selection: cyan at 20% opacity

Waveform viewer
- Background `--panel`, grid lines `#1a1a1a`
- Signal lines lime `#a3e635`, clock in cyan `#22d3ee`
- Bus values shown as labeled boxes with a 1px lime outline
- Cursor line: white at 60% opacity

Copilot chat
- User message: `--panel-raised` bubble, right aligned
- Copilot message: no bubble, left aligned, code blocks in `--panel-raised`
- Suggested fix card: 1px cyan border with "Apply" (primary) and "Dismiss" (ghost)
- Input box at the bottom: `--panel-raised`, placeholder "Ask about your Verilog"

Status bar
- Background `#050505`, muted text
- Lint count: amber for warnings, red for errors
- Simulation status: lime "Passed" or red "Failed"

## 6. States

| State | Style |
|---|---|
| Hover | Background `--panel-raised` |
| Focus | 2px cyan outline, 2px offset |
| Selected | Cyan left bar or underline |
| Disabled | Text `#4a4a4a`, no hover |
| Loading | Cyan text "Copilot is thinking..." with a 1.5px cyan pulse line |

## 7. Spacing and shape

- Spacing scale: 4, 8, 12, 16, 24px
- Radius: 6px controls, 8px panels, none on full-width bars
- Borders: always 1px `--border`
- No shadows, no gradients, no glow effects

## 8. Copy

- Buttons: verb first, short ("Run lint", "Simulate", "Apply fix")
- Errors: say what happened, then what to do
- Empty chat: "Ask about your Verilog" with 3 example prompts:
  - "Write a 4-bit counter with reset"
  - "Why is my testbench failing?"
  - "Explain this always block"

## 9. CSS variables (copy-paste)

```css
:root {
  --bg: #000000;
  --panel: #0a0a0a;
  --panel-raised: #111111;
  --border: #222222;
  --border-strong: #333333;
  --text: #e5e5e5;
  --text-muted: #8a8a8a;
  --accent: #22d3ee;
  --accent-2: #a3e635;
  --on-accent: #000000;
  --warning: #fbbf24;
  --error: #f87171;
  --radius: 6px;
  --radius-panel: 8px;
  --font-ui: Inter, system-ui, sans-serif;
  --font-code: "JetBrains Mono", "Fira Code", monospace;
}
```
