# Local library inspection and review

Approved v0.7 #81: add the `library` command group without changing the existing
LUT CLI. Commands share the verified Library API and report errors as one line.

1. Test list/show/review actions and filtering with CliRunner and a temporary
   library. Test offline HTML escaping, local previews, and action copy commands.
2. Implement list/show/fav/keep/reject/rm/restore/diff, reference preview,
   migrate/reindex/calibrate/gc and review-page generation. GC defaults to dry-run;
   deletion requires the explicit `--apply` flag.
3. Include pinned used-by lockfiles in show/review; no remote resources, inline
   SVG, or page mutation endpoints. Use verified reads and atomic writes.
4. Test the registered top-level CLI and run focused store/CLI regression tests.
   Pack import/export belong to v0.11.
