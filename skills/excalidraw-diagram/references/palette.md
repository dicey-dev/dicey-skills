# Excalidraw Semantic Palette & Typography

Use one consistent palette per diagram so color encodes role rather than noise.
All pairs below pair a light pastel fill with a high-contrast darker stroke so
shapes stay legible on Excalidraw's light canvas and remain readable under dark
mode inversion.

## Semantic Roles

| Role | Fill (`backgroundColor`) | Stroke (`strokeColor`) | Use for |
| --- | --- | --- | --- |
| Primary / Service | `#a5d8ff` | `#1971c2` | Core services, workers, compute, main pipeline steps |
| Entry / Client | `#d0bfff` | `#6741d9` | Users, clients, API gateways, triggers, UI entry points |
| Data / State | `#b2f2bb` | `#2f9e44` | Databases, caches, object storage, persistent volumes |
| Decision / Control | `#ffec99` | `#e67700` | Branches, routers, policies, queues, attention callouts |
| Boundary / Risk | `#ffc9c9` | `#c92a2a` | External untrusted zones, failures, blocks, security gates |
| Zone / Container | `#f1f3f5` | `#868e96` | Grouping frames, VPCs, hosts, swimlanes (`strokeStyle: "dashed"`) |
| Neutral Accent | `#e9ecef` | `#495057` | Supporting utilities, secondary components, legends |

## Text & Connectors

- Primary text & main arrows: `#1e1e1e`
- Secondary notes, subtitles, dashed return arrows: `#495057`
- Highlighted or error path arrows: `#1971c2` (happy path emphasis) or `#c92a2a`
  (error/reject path)

## Style & Typography Defaults

Pass defaults in Excaliself's top-level `style` object and override per element
only when needed:

- **Diagram look:**
  - Whiteboard / conceptual sketch: `roughness: 1`, `fontFamily: "hand-drawn"`,
    `roundness: "round"`, `fillStyle: "solid"`
  - Clean technical / architecture diagram: `roughness: 0`,
    `fontFamily: "normal"`, `roundness: "round"`, `fillStyle: "solid"`
  - Code / protocol / schema snippets: `fontFamily: "code"` on the note or box
- **Typography scale (`fontSize`):**
  - Diagram title (free-floating text): `28`–`32`
  - Zone / section header: `20`
  - Node label: `16`–`18`
  - Arrow label & callout annotation: `14`
- **Connector conventions:**
  - Synchronous / primary flow: `strokeStyle: "solid"`
  - Async / optional / return / event flow: `strokeStyle: "dashed"`
  - Reference / grouping link: `strokeStyle: "dotted"`
