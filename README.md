# concert-tools

Experimental Python utilities for inspecting, validating, and safely transforming Apple MainStage concert bundles.

The project exposes deterministic file-format primitives without owning setlist, scheduling, vendor-library,
user-interface, or personal-template policy. Interactive harnesses and headless workflow applications can compose
the same operations.

> [!CAUTION]
> The concert and OCuA/UCuA formats are undocumented and may change. Back up performance files and validate generated concerts in MainStage before using them live.

## Capabilities

- Inspect patch names, layers, UUIDs, and instance IDs.
- Validate channel UUIDs against embedded `.cst` identities.
- Validate outer and embedded mapping targets.
- Reject path traversal, symlinks, and binary-plist objects shared with unrelated settings.
- Clone a multi-layer patch with fresh UUIDs and concert-unique instance IDs.
- Remap every known `kGInstIDKey` reference.
- Read or rewrite one caller-selected text control, with an optional caller-selected embedded layout copy.
- Discover arbitrary `.patch` bundles and inspect their channel manifests.
- Combine compatible pre-positioned component patches into a standalone patch.
- Independently enumerate a concert's patches, a patch's channel strips, or a channel strip's plugins.
- Enumerate every mapping owned by a patch's screen controls, including destination strips and parameter coordinates.
- Enumerate declared native PST float slots or query named Audio Unit parameters for one selected plugin.
- Discover installed Logic parameter-name tables and enrich native PST values without bundling Apple metadata.

## Requirements

- macOS with Python 3.11 or newer.
- The `swift` command and macOS frameworks when editing attributed text or querying Audio Unit parameters.
- Compatible MainStage concert, patch, and channel-strip bundles for the requested operations.

## Install for development

```zsh
python3 -m venv .venv
.venv/bin/pip install '.[dev]'
```

## CLI

```zsh
concert-tools inspect "Performance.concert"
concert-tools inspect "Performance.concert" --json
concert-tools validate "Performance.concert"
concert-tools catalog "/path/to/patch/library"
concert-tools catalog "/path/to/patch/library" --inspect --json
concert-tools patches "Performance.concert" --json
concert-tools channel-strips "Patch.patch" --json
concert-tools plugins "Piano Layer.cst" --json
concert-tools parameters "Piano Layer.cst" --plugin 2 --json
concert-tools mappings "Piano.patch" --json
concert-tools copy-mapping "Piano.patch" --from-control "Knob 1" --to-control "Knob 2" --parameter-index 30
concert-tools parameter-metadata "Channel EQ" --json
concert-tools compose \
  "Piano Position 1.patch" \
  "Pad Position 2.patch" \
  "Organ Position 3.patch" \
  --name "Piano + Pad + Organ" \
  --output "Piano + Pad + Organ.patch"
```

`catalog` is vendor-neutral: it discovers patch bundles, and `--inspect` validates their names, channels,
setting files, UUIDs, and instance IDs. Vendor and workflow conventions belong in downstream applications.

`compose` accepts one or more component patches that were built against the same screen-control layout. It
combines every channel strip, allocates fresh instance IDs, assigns fresh channel UUIDs, merges shared mappings,
and emits one standalone `.patch` bundle. Source order is preserved. The command refuses incompatible mapping
graphs, ambiguous host archives, symlinks, duplicate identities, and existing output paths.

The enumeration commands are intentionally independent and return only one immediate level:

- `patches` accepts a `.concert` bundle.
- `channel-strips` accepts one `.patch` bundle.
- `plugins` accepts one `.cst` channel-strip setting.
- `parameters` accepts one `.cst` and the one-based plugin index returned by `plugins`.
- `mappings` accepts one `.patch` and returns one entry for each mapping owned by its screen controls.
- `copy-mapping` copies one caller-selected screen-control mapping to another identity and can retarget its plug-in
  parameter ID with a byte-preserving edit. Parameter IDs are opaque values that must come from a real mapping for the
  same plug-in parameter model; this command never infers IDs or product-specific controls.

Mapping enumeration preserves each control's identity and mapping order while reporting the mapping class, target
channel-strip instance ID and name, plug-in slot, parameter index, saved value, range, and discrete or momentary
behavior where those fields exist. It does not decide which mappings belong to a higher-level workflow.

Plugin enumeration reports file order, MainStage slot, role, preset format, displayed name, preset filename, and
Audio Unit component codes where available. For native PST plugins, parameter enumeration reads only the float-slot
count declared by the validated PST header and reports each used slot's stable index, byte offset, raw bits, and
current value. It then looks for the plugin's installed `CSParameterOrder.plist`, first in the user's Logic settings
and then in the system Logic settings. Validated metadata supplies `logic:<id>` identifiers and names using the
observed native mapping `PST index = Logic parameter ID + 1`. Unknown slots remain raw, the known unused sentinel is
omitted, and plugin-specific tail data is not interpreted as parameters. Use `--no-metadata` for raw output or one
or more `--metadata-root` arguments to use explicit roots.

`parameter-metadata` is an independent call that accepts a plugin display name and returns the selected installed
table without reading a concert. User tables take precedence over system tables. Concert Tools does not copy or
ship Apple parameter tables; it consumes the metadata installed on the current Mac and safely falls back when no
table exists.

For Audio Unit property-list states, parameter enumeration instantiates only the selected component in a short-lived
Swift helper process, applies its state, and reports the parameter tree's stable address, identifier, key path, name,
current value, range, unit, flags, and display string. Unsupported or malformed states fail explicitly; the command
never assigns guessed semantic names to raw byte offsets.

## Check a show before editing

```zsh
concert-tools doctor Performance.concert
concert-tools validate Performance.concert --text-control 'Large Text=96' --json
concert-tools controls Performance.concert --json
concert-tools validate-mappings Piano.patch --json
concert-tools diff Before.concert After.concert --ignore-ids
concert-tools diff Piano.patch Revised.patch --json
```

`doctor` counts listed patches, channel records, recognized plugins and readable mappings. It combines validation
with layout and Audio Unit diagnostics. When component codes are available it checks the local `auval -a` listing
once. Use `--no-au-check` for an offline bundle-only report. Missing components, unrecognized slots and controls
without patch mappings are warnings. A control may be intentionally unused or mapped at another level.
A listed component may still fail to load. Parameter IDs remain opaque.

`validate`, `validate-mappings` and `doctor` accept repeated `--text-control 'NAME=SIZE'` options to compare named
display controls with a unique embedded copy at the specified font size in each patch. Without explicit pairs,
a mismatch between equally sized groups of text values produces a warning. Diagnostics support `--json` and
exit with 1 for errors, 0 for success or warnings alone, and 2 for command failures.

`diff` matches patch nodes and channel settings by filename. A rename appears as removal and addition.
It reports patch order, layout controls, text, channel fields, plugins and mapping coordinates. Binary fingerprints
flag other setting changes without decoding arbitrary plugin state. `--ignore-ids` normalizes recognized
channel UUIDs and instance IDs while retaining mapping destinations by filename. JSON paths are arrays of keys.
Summary counts refer to change records. A completed comparison returns 0 even when differences exist.

## Edit screen-control mappings

Close the concert in MainStage. Work on a copy and use the names reported by `controls` and `mappings`.
These examples use independent input patches.

```zsh
concert-tools copy-mapping Piano.patch --from-control 'Knob 1' --to-control 'Knob 2' --dry-run
concert-tools copy-mapping Piano.patch --from-control 'Knob 1' --to-control 'Knob 2' --backup Original.patch
concert-tools retarget-mapping Pad.patch --control 'Knob 1' --target-instance-id 12 --plugin-slot 14
concert-tools remove-mapping Organ.patch --control 'Knob 2' --dry-run
concert-tools install-mapping Lead.patch --control 'Knob 3' --template Mapping.bplist \
  --target-instance-id 20 --plugin-slot 12 --dry-run
```

Mapping commands operate on all mappings owned by one control. Removing mappings leaves the workspace control
intact. Copy and install require `--replace` to overwrite a different existing destination. Installation takes
a raw per-control keyed archive from the mapping store. Use `--parameter-index` only with a known compatible
parameter ID. An instance change requires one source channel. Slot and parameter changes require an unambiguous
shared value for each requested field. A patch edit cannot confirm that the control exists in a separate concert
layout. Run `doctor` on the complete concert afterward.

All four commands stage a sibling copy, synchronize the recognized embedded host and validate the patch before
publishing with an atomic directory exchange. `--dry-run` runs the checks and discards the copy. `--backup PATH`
saves the original at a new path outside the edited bundle, with an existing parent. Dry runs skip backup creation.
Allow space for the full staged copy and any backup. Unsupported exchange operations fail without an in-place
fallback. Keep other writers closed while editing. The same options are available as `dry_run=True` and
`backup=Path(...)` on mapping functions, `rewrite_patch_text` and `install_layout_controls`.

## Library

```python
from pathlib import Path
from concert_tools import clone_patch, rewrite_patch_text, validate_concert

clone_patch(
    Path("Source.patch"),
    Path("Clone.patch"),
    name="Clone",
    instance_ids=[100, 101],
)
rewrite_patch_text(
    Path("Clone.patch"),
    "\x01IDENTITY:Caller Selected Control",
    "Replacement text",
    embedded_font_size=72.0,
)

issues = validate_concert(Path("Performance.concert"))
```

See [docs/format-notes.md](docs/format-notes.md) for the reverse-engineered structures and safety invariants, and
[docs/library-catalogs.md](docs/library-catalogs.md) for the extension boundary used by patch-library applications.
The CST plugin scanner was informed by the MIT-licensed LogicFiles format research; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Repository hygiene

Concert, patch, and channel-strip files are ignored by Git. Do not commit commercial templates, plugin content, performance files, or API credentials. Tests build a complete synthetic concert fixture in a temporary directory and include adversarial traversal, symlink, archive-sharing, and missing-mapping cases.

## Status

Alpha. The new transactional edits, mapping synchronization and diagnostics were tested with synthetic bundles. Verify edited copies in MainStage before performance use.

MainStage is a trademark of Apple Inc. This project is unofficial and is not affiliated with or endorsed by Apple.

## License

MIT
