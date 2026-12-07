---
paths:
  - "vault/raw/**"
  - "vault/wiki/**"
---
Prefer `hyalo` CLI for operations on markdown files in this vault:
- **Search/filter**: `hyalo find --property year=2024 --format text`
- **Tag filter**: `hyalo find --tag beleid --format text`
- **Body search**: `hyalo find "moral hazard" --format text`
- **Title regex**: `hyalo find --property 'title~=patroon' --format text`
- **Read frontmatter/metadata**: `hyalo find --file raw/auteur2024kw__ITEMKEY.md --format text`
- **Read content/sections**: `hyalo read raw/auteur2024kw__ITEMKEY.md` or `hyalo read <path> --section "Abstract"`
- **Mutate frontmatter**: `hyalo set --file <path> --property year=2024`
- **Move/rename** (rewrites wikilinks): `hyalo mv raw/notes/oud.md raw/notes/nieuw.md`
- **Backlinks**: `hyalo backlinks raw/auteur2024kw__ITEMKEY.md --format text`

Fall back to Edit for body prose changes, Write for new files, and Read when
hyalo doesn't cover the operation (e.g. reading raw markdown for rewriting).

Use `--format text` for compact output. Run `hyalo <command> --help` if unsure.
