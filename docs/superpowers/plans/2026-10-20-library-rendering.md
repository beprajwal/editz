# Library rendering and pinned execution

Continue approved v0.7 #75/#80. The authored edit remains unchanged; reframe,
compose and export all use the same expansion/lock. Existing native graphs stay
byte-identical when no assets are present.

1. Add adapter tests for exact native effect strings, stacked graphs, costs,
   keyframes, and custom transition frame counts at consecutive cuts.
2. Implement `assetlib/rendering.py` over verified StoredAsset payloads. Only the
   FX compiler emits asset graph options; labels and timeline operations remain
   renderer-owned. Reject unsupported engine/kind combinations.
3. Extend resolved transitions with an optional compiled span. Split the padded
   clip tail/head around the cut, render exactly d frames, and concatenate the
   unaffected prefix/remainder. Keep native transition code unchanged.
4. Feed expansion into reframe/compose/export, add whole-reel graph output, and
   include assets in draft identity. Resolve migrated looks/graphics through the
   migration adapter when available.
5. Run focused unit tests and actual ffmpeg composition checks for dimensions,
   frame counts, beat cut positions, locked identity and backward compatibility.
