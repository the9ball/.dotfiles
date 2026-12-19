---
name: gmail-filter-management
description: >
  Explain the Gmail filter generator in tools/gmail-filters: how to run extract and generate,
  what its summary codes, classifications and error codes mean, and which manual Gmail steps
  follow. Use when the user asks how to use the tool or how to act on its output. Do not use
  it to read the user's Bitwarden data, Gmail exports or reports, or to run the tool for them.
---

# Gmail filter management

## Role and boundaries

- Explain the tool and the manual steps; the tool's classification is authoritative. Do not
  re-judge, override or second-guess a classification, and do not invent extra steps.
- Do not read, open, summarize or ask the user to paste Bitwarden data, Gmail exports, address
  lists, reports or import XML. They contain personal addresses. Work from the summary line,
  error code and classification names the user reports.
- Do not run the tool, Bitwarden CLI or anything that touches Gmail on the user's behalf.
- The tool never talks to Gmail. Exporting, importing, editing and deleting filters are always
  the user's manual steps in Gmail's settings.

## Running the tool

Refer the user to `tools/gmail-filters/README.md` for the commands. Key points:

- Linux only (including the Linux side of WSL2), Python 3.12 or later, run as the normal user.
- Pipe `bw list items` into `extract` so that no plaintext vault file is written.
- Use a fresh Gmail export for every `generate` run.
- Outputs must go to a directory owned by the user, not writable by group or others, on ext4,
  xfs, tmpfs or overlay. Windows drives seen from WSL (`/mnt/c`), btrfs, network filesystems
  and FUSE are refused.

## Acting on the result

- `IMPORT_READY`: import the XML once in Gmail, export again and rerun; expect
  `IMPORT_NOT_NEEDED`. On first use, point the user to the README's first-import check (keep
  the previous export, create the label first, start with one address, compare filter counts
  afterwards). Gmail's help documents only the import steps; do not state that import adds
  rather than replaces, or how duplicates and missing labels are handled.
- `IMPORT_NOT_NEEDED`: nothing to import.
- `ACTION_REQUIRED`: the report lists each address that needs attention; any other additions
  are already in the XML.
  - C3: inspection only. Explain why the address was held back and that the user decides
    whether to change the existing filter's behaviour or remove the address from the list. Do
    not propose concrete edits or deletions of existing filters.
  - C4: the user edits the existing filter's label in Gmail, or deletes it and reruns with a
    fresh export.
  - C5: the user deletes the extra identical filters so exactly one remains.
- `LIMIT_EXCEEDED`: Gmail's limit of 1000 filters would be exceeded; the user must reduce
  existing filters or the list first.
- Unlisted managed filters are information only; delete one only if the user decides it is no
  longer needed.
- After every change in Gmail, export again and rerun before importing anything else.

## Errors

- `UNSUPPORTED_PLATFORM`: run inside Linux or the Linux side of WSL2.
- `UNSUPPORTED_FILESYSTEM`, `UNSAFE_OUTPUT_DIRECTORY`: choose a private directory such as one
  created with `mkdir -m 700` under the Linux home directory.
- `OUTPUT_EXISTS`: move or delete the earlier output; the tool never replaces files.
- `INVALID_OUTPUT_PATH`: each output needs a file name (not a directory path), and the report
  and the XML need two different paths.
- `INVALID_ARGUMENTS`: the command line is wrong; show `--help` rather than the typed values.
- `TOO_MANY_ADDRESSES`: more than 1000 addresses; split the list, for example by domain.
- `INPUT_UNREADABLE`, `INPUT_NOT_REGULAR_FILE`, `INPUT_TOO_LARGE`: check the input path and
  that it is the exported file itself.
- `OUTPUT_FAILED`: nothing from this run remains published.
- `INTERNAL_FAILURE`, `INTERRUPTED` (exit code 130): the run stopped unexpectedly. Outputs
  may or may not have been published, so check the output directory before rerunning.
- Any other code (such as `XML_*`, `INVALID_ADDRESS_LIST`, `UNSUPPORTED_ADDRESS`,
  `DUPLICATE_*`): the input does not fit the accepted format. Ask the user for the code only,
  never the file contents.
- In every failure case, leftover files named `.<name>.<random>.tmp` contain addresses and
  should be deleted.

## Limits to mention

- Detection is text based and not exhaustive.
- A domain-wide condition on a parent domain is not applied to subdomain addresses.
- Import behaviour (adding versus replacing, duplicates, missing labels) has not been verified
  by the tool and should be confirmed by the user on first use.
