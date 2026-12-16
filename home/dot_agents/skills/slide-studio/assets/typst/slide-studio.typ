// The JSON builder embeds the selected tokens from assets/themes.json below this template.
#import "@preview/touying:0.8.0": config-common, config-info, config-page, slide, touying-slides, utils
#import "@preview/cjk-spacer:0.2.1": cjk-spacer

#let studio-deck(theme, aspect-ratio: "16-9", language: "ja", region: none, info: (:), body) = {
  let body-fonts = ("BIZ UDPGothic", "Noto Sans CJK JP", "Hiragino Sans", "Yu Gothic")
  // Typst warns for missing fallbacks even if the primary font covers every glyph.
  let available = sys.inputs.at("slide-studio-regular-bold", default: lower(body-fonts.first())).split("\n")
  let fonts = body-fonts.filter(font => lower(font) in available)
  assert(fonts.len() > 0, message: "Install Regular and Bold weights of a Japanese body font: " + body-fonts.join(", "))
  let margin-x = 54pt
  set text(
    font: fonts,
    lang: language,
    region: region,
    size: 17pt,
    fill: theme.ink,
    number-width: "tabular",
  )
  set par(
    justify: false,
    leading: 0.50em,
    spacing: 13pt,
  )
  set list(
    indent: 8pt,
    body-indent: 8pt,
    spacing: 13pt,
    marker: text(fill: theme.main, [▪]),
  )
  set align(left)
  show math.equation: set text(font: ("New Computer Modern Math", ..fonts))
  show math.equation.where(block: true): set text(size: 20pt)
  set math.equation(numbering: none)
  show: cjk-spacer
  let footer-title = if type(info) == dictionary {
    info.at("info", default: info).at("title", default: none)
  } else { none }
  show: touying-slides.with(
    config-page(
      ..utils.page-args-from-aspect-ratio(aspect-ratio),
      margin: (x: margin-x, top: 32pt, bottom: 48pt),
      fill: theme.base,
      background: if theme.structure == "formal" {
        place(top, rect(width: 100%, height: 3pt, stroke: none, fill: theme.main))
      },
      footer: context {
        let page-num = counter(page).get().first()
        let total = counter(page).final().first()
        if page-num > 1 {
          pad(x: margin-x, block(width: 100%, inset: (top: 8pt), stroke: (top: 0.45pt + theme.line), grid(
            columns: (1fr, auto),
            align: (left, right),
            text(11.5pt, fill: theme.muted, if footer-title != none { footer-title } else { [] }),
            text(11.5pt, fill: theme.muted, number-width: "tabular", [#page-num / #total]),
          )))
        }
      },
    ),
    config-common(breakable: false, clip: false, detect-overflow: auto),
    info,
  )
  body
}

#let studio-tab-band(theme, tabs, active) = {
  let items = tabs.enumerate().map(((i, tab)) => box(
    fill: if i == active { theme.base },
    inset: (x: 12pt, y: 5pt),
    radius: theme.radius,
    text(12.5pt, weight: if i == active { "bold" } else { "regular" },
      fill: if i == active { theme.main } else { theme.muted }, tab),
  ))
  block(
    width: 100%, fill: theme.mainSoft, stroke: 0.5pt + theme.line,
    radius: theme.radius, inset: 4pt, below: 12pt,
    stack(dir: ltr, spacing: 4pt, ..items),
  )
}

#let studio-title-slide(theme, title, eyebrow, subtitle, meta-items) = slide[
  #v(1fr)
  #if eyebrow != none {
    let label = text(13.5pt, weight: "semibold", fill: theme.main, eyebrow)
    block(below: 16pt, if theme.structure == "casual" {
      box(fill: theme.mainSoft, radius: 99pt, inset: (x: 14pt, y: 5pt), label)
    } else if theme.structure == "technical" {
      block(width: 100%, fill: theme.mainSoft, stroke: (bottom: 0.6pt + theme.line),
        inset: (x: 12pt, y: 7pt), radius: theme.radius, label)
    } else {
      label
    })
  }
  #block(below: 18pt, text(32pt, weight: "bold",
    fill: if theme.structure == "casual" { theme.ink } else { theme.main }, title))
  #if subtitle != none {
    block(below: 0pt, text(17pt, fill: theme.muted, subtitle))
  }
  #v(1.3fr)
  #if meta-items.len() > 0 {
    line(length: 100%, stroke: if theme.structure == "formal" { 1pt + theme.main } else { 0.65pt + theme.line })
    block(above: 12pt, meta-items.map(item => box(text(13.5pt, fill: theme.muted, item))).join(h(24pt, weak: true)))
  }
]

#let studio-slide(theme, title, section, tabs, active, body) = slide[
  #if theme.structure == "technical" {
    if tabs.len() > 0 {
      studio-tab-band(theme, tabs, active)
    } else if section != none {
      studio-tab-band(theme, (section,), 0)
    }
  }
  #let section-badge = if theme.structure == "technical" or section == none {
    []
  } else if theme.structure == "casual" {
    box(fill: theme.mainSoft, radius: 99pt, inset: (x: 12pt, y: 4pt),
      text(12pt, weight: "bold", fill: theme.main, section))
  } else if theme.structure == "formal" {
    text(12.5pt, weight: "bold", fill: theme.main, section)
  } else {
    text(13pt, weight: "semibold", fill: theme.muted, section)
  }
  #block(
    width: 100%,
    stroke: (bottom: if theme.structure == "formal" { 0.85pt + theme.main } else { 0.6pt + theme.line }),
    inset: (bottom: 12pt),
    below: 0pt,
    grid(
      columns: (1fr, auto),
      gutter: 16pt,
      align: (left + bottom, right + bottom),
      text(21pt, weight: "bold", fill: if theme.structure == "casual" { theme.ink } else { theme.main }, title),
      section-badge,
    ),
  )
  #v(14pt)
  #v(0.7fr)
  #body
  #v(1fr)
]

#let studio-caption(theme, body) = {
  if body != none { block(above: 10pt, below: 0pt, text(13.5pt, fill: theme.muted, body)) }
}

#let studio-table(theme, headers, cells, numeric, highlight, caption) = {
  let formal = theme.structure == "formal"
  let head = headers.map(cell => text(weight: "bold", fill: if formal { theme.base } else { theme.main }, cell))
  let end = 1 + calc.quo(cells.len(), headers.len())
  let compact = end >= 6
  let lines = range(1, end + 1).map(y => table.hline(y: y, stroke: 0.55pt + theme.line))
  let cols = headers.len()
  let styled-cells = cells.enumerate().map(((idx, cell)) => {
    let row-idx = calc.quo(idx, cols)
    let col-idx = calc.rem(idx, cols)
    if highlight != none and row-idx == highlight and col-idx == 0 {
      text(weight: "bold", fill: theme.accent, cell)
    } else {
      cell
    }
  })
  block(below: 24pt, {
    if caption != none {
      block(below: 10pt, text(13.5pt, weight: "semibold", fill: theme.muted, caption))
    }
    set text(size: if compact { 15pt } else { 15.5pt }, number-width: "tabular")
    table(
      columns: (1fr,) * cols,
      inset: (x: 10pt, y: if compact { 6pt } else { 9pt }),
      align: (col, row) => if col in numeric { right } else { left },
      stroke: none,
      fill: (col, row) => {
        if row == 0 {
          if formal { theme.main } else { theme.mainSoft }
        } else if row - 1 == highlight {
          if formal { theme.mainSoft } else { theme.accentSoft }
        }
      },
      ..lines,
      table.header(..head),
      ..styled-cells,
    )
  })
}

#let studio-compare-or-flow(theme, groups, caption, flow: false) = block(below: 24pt, {
  let widths = ()
  let parts = ()
  for (i, group) in groups.enumerate() {
    if i > 0 and flow {
      widths.push(18pt)
      parts.push(align(center, block(inset: (top: 12pt), text(17pt, fill: theme.muted, [→]))))
    }
    widths.push(1fr)
    let color = if group.highlight { theme.accent } else { theme.main }
    parts.push(block(
      width: 100%,
      stroke: (top: 2pt + if group.highlight { theme.accentFill } else { theme.main },
        left: if i > 0 and not flow { 0.6pt + theme.line } else { none }),
      inset: (top: 10pt, left: if i > 0 and not flow { 10pt } else { 0pt }),
      {
        if group.label != none {
          block(below: 5pt, text(13pt, weight: "bold", fill: theme.muted, group.label))
        }
        block(below: 8pt, text(17pt, weight: "bold", fill: color, group.title))
        set text(size: 15pt)
        if group.at("ordered", default: false) {
          enum(spacing: 5pt, ..group.items)
        } else {
          list(spacing: 5pt, ..group.items)
        }
      },
    ))
  }
  grid(columns: widths, gutter: if flow { 4pt } else { 12pt }, align: top + left, ..parts)
  studio-caption(theme, caption)
})

#let studio-stat-hero(theme, stats, items, summary, caption) = block(below: 24pt, {
  grid(columns: (1fr,) * stats.len(), gutter: 12pt, align: top + left,
    ..stats.enumerate().map(((i, stat)) => block(
      width: 100%,
      stroke: (top: 2pt + if stat.highlight { theme.accentFill } else { theme.main },
        left: if i > 0 { 0.6pt + theme.line } else { none }),
      inset: (top: 10pt, left: if i > 0 { 10pt } else { 0pt }),
      {
        block(below: 6pt, text(34pt, weight: "bold", fill: if stat.highlight { theme.accent } else { theme.main }, stat.value))
        text(15pt, fill: theme.muted, stat.label)
      },
    )),
  )
  if items.len() > 0 { block(above: 13pt, list(spacing: 6pt, ..items)) }
  if summary != none { block(above: 13pt, summary) }
  studio-caption(theme, caption)
})

#let studio-panel(theme, body) = block(
  width: 100%, fill: theme.surface, stroke: 0.55pt + theme.line,
  radius: theme.radius, inset: (x: 16pt, y: 12pt), body,
)

// Keep KPI/theorem headings in the theme's main color to match HTML mode (accent stays <= 5%).
#let studio-panel-emphasis(theme) = theme.main

#let studio-kpi(theme, label, value, boxless: false) = {
  let body = [
    #block(below: 10pt, text(13.5pt, weight: "bold", fill: theme.muted, label))
    #text(26pt, weight: "bold", fill: studio-panel-emphasis(theme), value)
  ]
  if boxless {
    block(width: 100%, stroke: (top: 2pt + theme.main), inset: (top: 8pt), body)
  } else {
    studio-panel(theme, body)
  }
}

#let studio-columns(theme, left-body, right-body) = block(
  below: 0pt,
  grid(
    columns: (1fr, 1fr),
    gutter: 24pt,
    align: top + left,
    left-body, right-body,
  ),
)

#let studio-math(theme, source, name, caption) = {
  let numbered = name != none
  let equation = math.equation(
    block: true,
    numbering: if numbered { "(1)" } else { none },
    eval(source, mode: "math"),
  )
  let rendered = if numbered { [#equation#label(name)] } else { equation }
  let styled = block(
    width: 100%,
    fill: theme.mainSoft,
    stroke: 0.55pt + theme.line,
    radius: theme.radius,
    inset: (x: 18pt, y: 12pt),
    below: 0pt,
    rendered,
  )
  block(below: 24pt, {
    styled
    studio-caption(theme, caption)
  })
}

#let studio-theorem(theme, kind, title, body) = block(below: 24pt, studio-panel(theme, [
  #block(below: 12pt, [
    #text(15pt, weight: "bold", fill: studio-panel-emphasis(theme), kind)
    #if title != none {
      h(8pt)
      text(15pt, weight: "semibold", fill: theme.muted, title)
    }
  ])
  #set text(size: 16pt)
  #par(leading: 0.48em, body)
]))

#let studio-bar-chart(theme, label, items, unit) = {
  let max-val = calc.max(1e-9, ..items.map(it => it.value))
  block(below: 24pt, {
    if label != none {
      block(below: 10pt, text(13.5pt, weight: "semibold", fill: theme.muted, label))
    }
    grid(
      columns: (auto, 1fr, auto),
      column-gutter: 12pt,
      row-gutter: 8pt,
      align: (right + horizon, left + horizon, right + horizon),
      ..items.map(it => {
        let pct = calc.min(100%, calc.max(0%, it.value / max-val * 100%))
        let val-str = str(it.value) + if unit != none { "\u{00a0}" + unit } else { "" }
        (
          text(14pt, weight: if it.highlight { "bold" } else { "regular" },
            fill: if it.highlight { theme.accent } else { theme.ink }, it.label),
          box(width: 100%, height: 14pt, fill: theme.surface, radius: 2pt,
            rect(width: pct, height: 100%, fill: if it.highlight { theme.accentFill } else { theme.muted }, radius: 2pt)),
          text(14pt, weight: if it.highlight { "bold" } else { "regular" },
            fill: if it.highlight { theme.accent } else { theme.muted }, number-width: "tabular", val-str),
        )
      }).flatten(),
    )
  })
}

#let studio-svg(theme, source, caption) = block(below: 24pt, {
  align(center, image(bytes(source), format: "svg", width: 100%))
  studio-caption(theme, caption)
})

#let studio-code(theme, body, lang) = studio-panel(theme, {
  set raw(theme: none)
  show raw: set text(size: 14pt)
  if lang != none {
    let label = text(font: "DejaVu Sans Mono", size: 12pt, fill: theme.main, lang)
    block(below: 8pt, if theme.structure == "technical" {
      box(fill: theme.mainSoft, radius: theme.radius, inset: (x: 8pt, y: 3pt), label)
    } else { label })
  }
  let code = raw(body, block: true, lang: lang)
  // The slide-wide overflow check cannot see inside a fixed-width column.
  layout(size => {
    // Unconstrained grid measurement gives zero width before subtracting panel insets.
    if size.width > 0pt {
      let code-width = measure(code).width
      assert(code-width <= size.width, message: "Code line exceeds available width ("
        + repr(code-width) + " / " + repr(size.width) + "); split or shorten the line.")
    }
    code
  })
})
