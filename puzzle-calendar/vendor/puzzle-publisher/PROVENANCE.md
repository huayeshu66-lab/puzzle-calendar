# Bundled Puzzle Publisher core

This directory contains an unchanged source snapshot copied on 2026-12-02 from the maintainer's locally installed `puzzle-publisher/runtime` package. The source package reported version **0.2.0**; its `puzzle_engine` module reports **0.1.0**, and `puzzle_publisher` reports **0.2.0**.

Only the nine Python modules needed by the calendar's native content generator and PDF renderer are included. Each copied file matched the source package's registered SHA-256, and each destination was checked against its source. Exact paths, byte sizes, hashes, versions, and the source package manifest hash are recorded in [SOURCE-MANIFEST.json](SOURCE-MANIFEST.json).

The included core provides native Sudoku, black-and-white Nonogram, and rectangular maze generation/checking, difficulty evaluation, and shared PDF drawing. The complete Publisher CLI, its POSIX process supervision and file locking, package configuration data, caches, and system fonts are not included. The calendar continues to use its own planning, rendering, and PDF checks.

## License provenance

On 2026-12-02, the maintainer confirmed that `puzzle-publisher` is their own project and authorized its release together with Puzzle Calendar. These nine maintainer-owned modules are distributed under the project MIT license. The accompanying [LICENSE](LICENSE) is an exact copy of the distribution’s root `LICENSE`, preserving its existing copyright notice. This authorization is recorded from the maintainer’s confirmation; no third-party author or license has been inferred. Existing notices and licenses for external dependencies elsewhere in Puzzle Calendar remain separate and unchanged.

## Integration

The calendar resolves an explicit `--publisher-dir` first, then this bundled core, then the previous sibling or Codex-installed locations. Third-party Python dependencies and Chinese fonts are supplied separately by the surrounding distribution. This directory is not a standalone replacement for the full `puzzle-publisher` command-line application.
