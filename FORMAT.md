# Twisted Mirror Capsule Format v1–v3 (application 1.0.0)

This document specifies the recoverable file format independently of the Twisted Mirror application. Version 1 stores raster-image metadata. Version 2 extends target metadata for documents, ebooks, audio, and video. Version 3 adds password slots for efficient encrypted collections while retaining the same PNG chunk transport and authenticated package layout.

Twisted Mirror 1.6 adds native carrier transport and the `archive`, `office`, and `generic` target kinds. The target's regular name, compound extension, MIME, size, and SHA-256 are sufficient for recovery. No archive index is stored.

## Host invariants

A Twisted Mirror host is a conforming PNG. New chunks are inserted immediately before `IEND`; content after `IEND` is never used. All pre-existing bytes remain unchanged and in the same order. Removing every recognized Twisted Mirror chunk therefore restores the original byte stream unless another application has rewritten the PNG.

Several capsules may coexist. Each has its own UUID, manifest, payload parts, optional password, collection position, and host provenance. A capsule can be removed without rewriting unrelated PNG chunks or the other capsules.

## Manifest

Each capsule has one uncompressed `iTXt` chunk with keyword `Twisted Mirror Manifest`. Its UTF-8 JSON value contains:

| Field | Meaning |
| --- | --- |
| `schema` | `twisted-mirror-capsule` |
| `version` | `1` for unencrypted raster images; `2` for unencrypted mixed media; `3` for password-slot encryption |
| `capsule_id` | UUID that owns the manifest and payload parts |
| `profile` | `standard_text` or `private_text` |
| `created_utc`, `software` | Creation provenance |
| `details_encrypted` | Whether public target details were replaced with a placeholder |
| `target` | Public target metadata, or an encrypted-details placeholder |
| `payload` | Encoding, compression, encryption flag, sizes, part count, and SHA-256 |
| `crypto` | Legacy per-capsule AES-GCM/Argon2id parameters, v3 password-slot data, or `null` |
| `collection` | Optional stable ordering information |
| `host` | Optional original host filename used during clean restoration |

Unknown fields must be ignored. Unknown major versions must be reported rather than guessed. Physical manifest order is the fallback collection order.

### Target metadata

All authoritative targets include `name`, `mime`, `size`, `sha256`, `kind`, and `extension`.

| `kind` | Additional version-2 fields |
| --- | --- |
| `image` | `width`, `height`, `image_format`, `frame_count` (also valid in v1) |
| `text` | `text_encoding`, `newline_style` |
| `rtf` | `text_encoding`, `newline_style`, `document_format` |
| `ebook` | `ebook_title`, `ebook_authors`, `ebook_language`, `chapter_count`, `ebook_format` |
| `pdf`, `djvu` | `document_format`, `page_count` |
| `audio` | `audio_format`, `audio_codec`, `duration_ms`, `sample_rate`, `channels` |
| `video` | `video_format`, `video_codec`, `duration_ms`, `width`, `height` |

When details are hidden, the public `target` object contains only a generic name and `details_encrypted: true`. The complete metadata object lives inside the authenticated encrypted package.

## Standard Text parts

Every payload part is a compressed `iTXt` chunk with keyword `Twisted Mirror Data`. Its decompressed ASCII text is:

```text
TM1|capsule-uuid|part-index|part-count|base64-text
```

Part indices are zero-based decimal integers. Physical PNG chunk order is not significant.

## Private Text Capsule parts

Each part uses the private ancillary safe-to-copy chunk type `tmDc`. Chunk data starts with this big-endian header:

| Field | Size |
| --- | ---: |
| Magic `TMDC` | 4 bytes |
| Private-part header version (`1`) | 1 byte |
| Flags (`bit 0 = zlib`) | 1 byte |
| Reserved (`0`) | 2 bytes |
| Capsule UUID | 16 bytes |
| Part index | 4 bytes |
| Part count | 4 bytes |
| Decompressed text length | 4 bytes |

The remainder contains the Base64 text segment, normally as an independent zlib stream. The PNG CRC covers the complete `tmDc` chunk. The private-part header version is independent of the manifest format version.

## Payload pipeline

```text
original target bytes
  → optional target zlib compression
  → optional authenticated encrypted package
  → Base64 text
  → ordered iTXt or tmDc parts
```

Automatic compression is retained only when it reduces target size by at least two percent. Encoders may use temporary files and incremental Base64/chunk production; this changes memory use, not the serialized format. Encryption uses AES-256-GCM. Current Argon2id work factors are 64 MiB memory, three iterations, and four lanes.

The encrypted package is `TMP1`, a four-byte big-endian metadata length, canonical UTF-8 target-metadata JSON, then the optionally compressed target bytes. AES-GCM associated data binds the schema version, capsule UUID, profile, compression mode, privacy flag, and applicable cryptographic parameters.

## Version 3 password slots

Every distinct plaintext password assigned during an embedding job creates one password slot. Capsules assigned equal passwords carry identical copies of that slot record and therefore have the same `slot_id`. The grouping is visible in the manifest even when target details are hidden.

| `crypto` field | Meaning |
| --- | --- |
| `key_mode` | `password-slot-v1` |
| `slot_id` | Random UUID identifying the password group |
| `kdf`, `salt`, `memory_kib`, `iterations`, `lanes` | Argon2id KEK parameters; the salt is random per distinct password slot |
| `wrap_cipher` | `AES-256-GCM` |
| `wrap_nonce`, `wrapped_key` | Nonce and authenticated ciphertext for the random 32-byte slot key |
| `key_derivation` | `HKDF-SHA256` |
| `cipher`, `nonce` | Per-capsule `AES-256-GCM` payload cipher and random nonce |

The password-derived KEK unwraps the slot key. HKDF-SHA256 derives each capsule key from that slot key with the capsule UUID in the domain-separated `info` field. Thus one successful Argon2id operation unlocks the group, while every payload still has a distinct encryption key and nonce. Slot wrapping and capsule payloads use separate authenticated associated-data records. A decoder may cache an unwrapped slot key in memory, but must not serialize it or the plaintext password.

Legacy encrypted v1/v2 capsules use their original per-capsule Argon2id salt and key derivation. They cannot receive the unique-slot performance optimization without being re-embedded as v3.

## Validation

A conforming decoder must enforce all of these checks before committing output:

1. Validate the PNG signature, chunk ordering, length bounds, and every PNG CRC.
2. Require all part capsule IDs, indices, and counts to match their manifest.
3. Reject missing or duplicate indices and malformed private headers.
4. Decode Base64 strictly and enforce configured decoded-size limits.
5. Verify transformed payload length and SHA-256 before decryption.
6. Authenticate AES-GCM before accepting private metadata or payload bytes.
7. Bound decompression to the declared target size.
8. Verify the final target size and SHA-256.

## Compatibility

Twisted Mirror 1.6 reads capsule versions 1, 2, and 3. New unencrypted raster-image capsules remain v1, other unencrypted targets use v2, and new encrypted capsules use v3. PNG serialization is unchanged. Earlier releases do not read native carriers; their PNG extraction tools may still recover a target with an unfamiliar type if they support its capsule version. All three versions may coexist in a collection.

## Native carriers (transport version 1)

A native TM record contains the ASCII tag `TwistedMirror`, a NUL byte, and a version byte `0x01`, followed by one complete logical PNG-style record. The record is a big-endian uint32 data length, four-byte type (`iTXt` manifest or `tmDc` part), data, and big-endian CRC-32 over type and data. There is no PNG header or IEND in native records. This reuses the bounded private-text payload codec; it does not place a nested PNG in the carrier. Part IDs, indices, and digests operate as above.

| Host | Native record placement |
|---|---|
| WebP | RIFF FourCC `TWMc`, with normal RIFF size and padding. `TWMh` with the wrapper tag marks an extended header that TM created from simple WebP; remove the marker and generated header when no remaining data needs it. |
| JPEG | APP11 with the wrapper tag before the first SOS; native output uses 64 KiB logical text parts so compressed records fit the APP11 segment size. |
| GIF89a | Application identifier and authentication bytes `TWMIRROR001`, then normal GIF data sub-blocks with the concatenated record, before the trailer. |
| FLAC | APPLICATION block type 2 using identifier `TwMr`, then the wrapper. Restore the last-block flag to the last surviving metadata block. |
| MP4 | Top-level `uuid` box user type `92415ddd-a92d-49ad-9bf9-905b893b1623`, then the wrapper. Write a contiguous trailing run so removal does not move earlier media offsets. |
| MKV | Native Matroska AttachedFile elements containing wrapper and logical records; a unique native recovery attachment records SHA-256, base length and exact original patch bytes. |
| PDF | Unfiltered embedded-file streams named `TwistedMirror-capsule-NNNNNN.bin` in the embedded-file name tree. A PDF comment `%TWM16 BASE_LENGTH BASE_SHA256 REVISION_SHA256` before the final `startxref` records the base prefix length, its SHA-256, and the SHA-256 of the complete result with the comment and its leading newline removed. |

PDF removal rebuilds from the digest-checked base prefix and writes only retained records. A metadata edit creates a new base before the capsule revision; removing capsules therefore keeps the ordinary metadata edit but removes the TM revision bytes. A missing or invalid marker is not authority to truncate a PDF. Preserve unrelated attachments and verify the host and capsule set before replacing outputs.


## TARGET organization (stable 1.0.0; development 1.8.2–1.8.6)

Stable application 1.0.0 is a public version reset of development 1.8.6 rev3. This does not reset or downgrade any on-disk capsule or layout schema.

Capsule format v1–v3 is unchanged. The organization schema version 1 records folder IDs/names and stable capsule IDs ordered by parent, with root represented by the empty string and optional per-folder `sort_modes`. A separate internal logical `iTXt` record keyword `TwistedMirror.Layout` is transported by each supported HOST adapter (the same reversible wrapper as other TM logical records outside PNG). It contains no capsule manifest and is never listed as a TARGET or extractable capsule.

Serialize the layout as UTF-8 JSON (at most 8 MiB), compress using zlib, then split the compressed bytes into 36 KiB or smaller parts. Each uncompressed iTXt payload is `TM-LAYOUT1|<SHA256 of original JSON>|<zero-based index>|<total count>|<Base64 of compressed part>`. The multipart limit fits native JPEG APP11 segments, and existing carrier size limits still apply. The reader bounds compressed and decompressed bytes, checks all part indices and agreement, rejects duplicate/missing/conflicting parts and trailing compressed data, verifies the full original SHA-256, and validates the tree (no duplicate items, cycles, or orphan folder lists). Compression and Base64 hide readable labels from casual metadata inspection, **not a confidentiality guarantee**. The protected internal owner token is not a capsule UUID and is never shown in the capsule list.

Verified full saves replace only these logical layout parts, compare all untouched capsule records, verify byte-exact stripped original HOST recovery, and rebuild the structural capsule offset index before resuming operations. Append reconciles added IDs into root, selective removal prunes missing IDs, and Remove All or removal of the final capsule strips layout too. Copy/Paste stores newly duplicated capsule IDs and folder trees in a staged copy before atomic replacement. Legacy adjacent JSON is read only when embedded metadata is absent, migrated on layout edit or explicit embed-layout command, and removed only after verified replacement and exact fingerprint match. Old 1.8.0 PNG removal does not recognize this keyword; use stable 1.0.0 or a development release from 1.8.2 through 1.8.6 rev3 for complete removal in all supported carriers.

In application 1.8.3, the ordered children for each parent are stable-partitioned into folders then capsules. Within each category manual order is preserved; view sorting is separate. Older mixed lists remain valid and normalize in memory without marking the layout dirty. A subsequent genuine layout save persists the canonical arrangement. Schema version 1 and carrier encoding are unchanged. In application 1.8.4, importing a directory builds the same layout schema from the staged folders and the actual generated capsule IDs, in the same verified embed transaction. Only relative folder labels and capsule IDs enter the layout; source paths are not persisted. No payload capsule is created for a directory, including empty directories.

### MKV native fast layout (1.8.2)

A verified whole-HOST rewrite provisions two reserved Matroska AttachedFile records named `TwistedMirror-layout-a-v2.bin` and `TwistedMirror-layout-b-v2.bin`. Neither is a capsule. Each uses a power-of-two fixed data capacity (64 KiB to 16 MiB) and three 4096-byte pages of guard space; the slot begins on a 4096-byte boundary. Slot header is big-endian `>16sQI32s`: magic `TMlayout-slot-v2` (NUL-padded), unsigned 64-bit generation, unsigned 32-bit packed length, SHA-256 of generation/length and packed bytes. The packed layout is the bounded zlib-compressed UTF-8 JSON. On update, write and fsync the inactive bank body first, then write and fsync its header; read back and validate. Readers select the newest valid generation, rejecting corrupt/torn slots and preserving the previously committed bank. The receipt and all media, native attachment and capsule bytes are unchanged on fast saves. If the geometry is unsupported or capacity inadequate, provision/grow through a fully verified atomic rewrite. If both slots are corrupt, do not overwrite the layout blindly. Remove All restores the verified original, removing both banks. Older versions do not understand these reserved layout slots: use stable 1.0.0 or a development release from 1.8.2 through 1.8.6 rev3 for their layout and subsequent edits. Avoid concurrent external changes to an open HOST; a cached index is used only while its file fingerprint remains valid. The layout is obfuscated, not encrypted.

## Native Matroska HOST (application 1.8.0)

The format follows RFC 9559 (Matroska) and RFC 8794 (EBML). A single Segment with known-length children and one leading SeekHead supports a reversible patch: the SeekHead and adjacent Void are resized within their original allocation; the existing Attachments element, if any, becomes a same-length Void; existing AttachedFile elements (including filenames, UIDs, descriptions and binary data) are copied verbatim to the new Attachments at the end of the Segment. Segment length is updated in its existing VINT width (unknown Segment length stays unknown). No Cluster, Cues, Tracks, Tags, Chapters, or other retained element moves. The SeekHead CRC, when present, is recalculated. Native file attachments store the usual logical wrapper. The recovery attachment contains the original base length and SHA-256 and the old bytes for each bounded overwritten region. It is not secret or a cryptographic signature.

Append, selective removal, protection changes and full removal first reconstruct and validate the clean base; they never remux. Removing all records restores the exact original bytes. File edits made outside this adapter may invalidate recovery, in which case modification is refused. Existing exact-width text metadata edits recompute ancestor CRCs and rebuild the recovery receipt for the explicitly edited base; original media and other attachment bytes remain unchanged. Multiple SeekHeads/Attachments, Segment-level CRC, unknown-length nested elements, insufficient padding, or an unrecognized layout are read-only or rejected. No WebM HOST support is implied by EBML recognition.

Independent spec: https://www.rfc-editor.org/rfc/rfc9559.html and https://www.rfc-editor.org/rfc/rfc8794.html.
