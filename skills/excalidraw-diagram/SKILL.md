---
name: excalidraw-diagram
description: Create or edit clear, well-structured Excalidraw diagrams using Excaliself MCP (or standalone .excalidraw files). Use when the user asks for an Excalidraw drawing, architecture diagram, system map, workflow, state/data flow, concept visual, or clickable wireframe prototype.
---

# Excalidraw Diagram

Design clear, intentional Excalidraw diagrams that communicate structure at a
glance, verified visually before saving or proposing changes.

Read [references/palette.md](references/palette.md) before picking colors or
typography defaults so every diagram shares one cohesive semantic palette.

## 1. Plan the Visual Argument

Before writing any elements, decide what the diagram is trying to explain:

- **Let structure carry meaning.** Avoid uniform grids of identical boxes. Pick
  a layout that mirrors the concept: left-to-right pipeline, layered tiers,
  hub-and-spoke, decision tree, state loop, timeline, side-by-side comparison,
  or nested trust/network zones.
- **Calibrate depth to the request.** Keep conceptual sketches sparse and easy
  to scan. For technical or architecture diagrams, inspect the actual codebase
  or config first and label concrete details (real service names, ports,
  protocols, routes, queues, or short payload examples) instead of vague
  placeholders.
- **Separate hierarchy from containers.** Use bordered shapes for real entities
  and dashed boxes for logical zones; use free-floating text for titles,
  section captions, and callout notes.
- **Keep labels tight.** Aim for 1–3 short lines per node and 1–3 words on
  arrows. Put longer explanations in a node body or a separate callout note.
- **Limit color meaning.** Assign colors by semantic role from
  [references/palette.md](references/palette.md) rather than decorating each
  box differently.

## 2. Excaliself MCP Workflow (Preferred)

When the `excaliself` MCP server is available, use it as the primary authoring
and visual-verification backend.

### Discover context first

- Call `list_spaces` when placing a drawing outside `"private"` or when unsure
  what spaces exist. Default to `"private"` unless the user asks for a shared
  space, and confirm `"permission": "edit"` before writing to a shared space.
- Call `list_folders` if the user names a folder, and `list_library_items` when
  reusing team icons or UI components.

### Choose the right authoring mode

Pick the simplest mode that expresses the layout cleanly:

- **Auto-layout `elements` (default for flows and architectures):** Pass
  `rectangle`, `ellipse`, `diamond`, and `text` items **without `x`/`y`**, join
  shapes by `id` using `arrow` or `line` (`from`, `to`), and set `direction`
  (`"LR"` for pipelines/timelines, `"TB"` for hierarchies/stacks). Excaliself
  wraps labels, sizes shapes to fit, and routes arrows automatically.
- **Mermaid (`mermaid`):** Good for quick flowcharts with titled subgraphs and
  node styling via `style id fill:#...,stroke:#...`. Only `flowchart` / `graph`
  diagrams are supported (`classDef`, `class`, and other Mermaid diagram types
  are not). You can combine `mermaid` with `elements` and connect arrows to
  Mermaid node IDs.
- **Manual `x`/`y` coordinates:** Use only when auto-layout cannot express the
  composition (grids, swimlanes, layered zones, or illustrations). Coordinates
  use top-left pixel origin (`y` grows downward); leave generous spacing so
  labels and arrows never collide.
- **Clickable prototypes (`embeds`):** Pass up to 10 HTML+CSS screens in reading
  order, omit `x`/`y` for row layout, and wire unique button IDs with
  `links: [{button, to}]`. Scripts, remote assets, external links, and form
  submissions are blocked.
- **Large or externally generated scenes (`import_scene`):** Use for raw
  `.excalidraw` JSON files (up to 50,000 elements) when exceeding
  `create_drawing`'s 500-element limit or importing ELK-laid-out scenes. Pass
  large scenes as a JSON string and keep the full tool call under 4 MB.

Set top-level `style` defaults (for example `{"roughness": 0}` for clean
architecture diagrams or `{"roughness": 1}` for whiteboard sketches) and
override only individual elements that need emphasis.

### Visual verification loop (required)

Never save or propose a diagram blind:

1. **New drawings via `create_drawing`** (`elements`, `mermaid`, `embeds`, or
   `libraryItems`): Call `preview_drawing` with the full content first (nothing
   is saved). Read every reported layout issue **and** inspect the returned PNG
   yourself for crowding, awkward arrow paths, clipped text, weak contrast, or
   unbalanced whitespace. Fix any issues and preview again until clean, then
   call `create_drawing` once with the verified input and return the drawing's
   title, ID, and link.
2. **Imported scenes via `import_scene`** (raw `.excalidraw` JSON):
   `preview_drawing` does not accept raw `.excalidraw` scenes. Instead, check
   the scene JSON locally first (valid JSON, unique IDs, consistent bindings,
   non-overlapping bounds — plus a local PNG render if available), call
   `import_scene`, then inspect the result with `export_drawing`
   (`format: "png"`). If the render shows problems, either fix the scene and
   re-import (trashing the draft with `trash_drawing`) or propose targeted
   adjustments through `preview_drawing_edit` → `edit_drawing`.

### Editing existing drawings safely

1. Inspect the existing canvas with `read_drawing` (pass `embedId` when reading
   an HTML screen) to preserve existing elements, style, scale, and IDs.
2. Test your `add` / `change` / `remove` / `embeds` payload with
   `preview_drawing_edit` (without `summary`) and inspect the returned PNG and
   layout warnings until clean. Match the drawing's existing visual style unless
   asked to restyle it.
3. Propose the edit with `edit_drawing` and a concise one-line `summary`.
4. **Apply semantics:** Excaliself does not modify an existing drawing until
   the user clicks **Apply** in the browser. If `edit_drawing` returns
   `"pending"`, give the user the drawing link and never claim the edit is
   applied until `edit_drawing` or `get_drawing_edit` reports `"applied"`.

## 3. Standalone Fallback (No Excaliself MCP)

When `excaliself` MCP is unavailable or the user explicitly wants a local file:

- Write a valid `.excalidraw` JSON document (`type: "excalidraw"`, `version: 2`,
  `elements`, `appState`, `files`) using bound text (`containerId` +
  `boundElements`) and bound arrows (`startBinding` + `endBinding`) so labels
  and connectors stay attached when moved.
- For dense graphs (10+ nodes) where manual coordinates get fragile, prefer an
  auto-layout CLI such as `npx -y @swiftlysingh/excalidraw-cli` (DSL or DOT
  with ELK.js layout) if available, then refine or import the `.excalidraw`
  output.
- Check the generated JSON for valid syntax, unique IDs, consistent bindings,
  and non-overlapping bounding boxes; if a local browser/renderer is available,
  render to PNG and visually inspect it before finishing.
