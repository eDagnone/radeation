# Local tools

The maintained verification tools are listed below. External tools and local investigation artifacts are excluded from version control.

| Location | Contents |
| --- | --- |
| `external/gcn_oracle/` | Independent comparison tools, generators, Ghidra scripts, and their evidence |
| `external/RaBiT-2.2.1/`, `external/rabit_oracle/` | RaBiT binary and native comparison driver |
| `external/rabit/runtime/` | Preserved RaBiT Wine environments, native captures, and build outputs; used by the integrity tests |
| `external/radedit/`, `external/COMBIOS-decomp/` | External editors, source archives, native interpreter evidence, and verification tools |
| `external/downloaded-tools/` | RBE, MCT, and related downloaded tools and research |
| `external/audit-helpers/`, `external/ui-latency/` | Historical investigation helpers retained for review; some still target earlier application module names |
| [gcn_oracle/](gcn_oracle/) | Existing maintained Python verification tools |
| [powerplay/](powerplay/) | Python replay of saved PowerPlay reference results |

Retained external-tool audit checklists and decision records are grouped under `.audit/completed/`. Linux and application-behavior audits, including their implementation worktrees, were removed. Worktrees containing separate-tool or mixed native investigations remain in place. Analysis reports and reference data used by documentation or tests remain under `analysis/`; this cleanup does not declare those investigations complete merely because their files are old.
