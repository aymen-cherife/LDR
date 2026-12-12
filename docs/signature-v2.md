# Signature formats v2 and v3 (current)

Current recordings use v3. The shared encoding below began in v2; the
“Format v3 (C2)” section defines the current changes and their safety reasons.

Each value is encoded into a BLAKE2b digest with a 16-byte output, no key, salt or personalization. The digest is represented as lowercase hexadecimal. `+` denotes an incomplete structural read and `~` denotes a sketch. Existing status words keep their meaning.

All fixed-width numbers are little-endian. Lengths and counts are unsigned 64-bit integers. Text is UTF-8 with `surrogatepass`. Every tag below is one ASCII byte. A length-prefixed payload is the tag, an unsigned 64-bit byte length, then the bytes.

- None is `N`; booleans are `T` and `F`.
- Signed integers in the 64-bit range are `i` followed by eight two's-complement bytes. Other integers are `I`, a byte length and the shortest signed two's-complement representation.
- Floats are `f` and eight IEEE-754 bytes. All NaN bit patterns become `0x7ff8000000000000`. Signed zero is retained. Complex numbers are `c` followed by two such eight-byte float payloads.
- Strings use `s`, bytes `b`, and bytearrays `B`, each followed by its length-prefixed bytes. Temporary paths in strings are normalized before encoding.
- Lists `l`, tuples `t` and dictionaries `d` have a count followed by their elements. Dictionary keys and values are interleaved in insertion order. Sets `e` and frozensets `z` have a count followed by their sorted 16-byte element digests.
- A cycle is `@` followed by its unsigned 64-bit ancestor distance. Object identity and memory addresses are never encoded.
- Objects have `O`, the length-prefixed UTF-8 module-and-qualname identity, a field count and fields. Builtin subclass content and exception arguments precede slots. “Real layout” includes only member slots created by `__slots__` on Python heap classes, read through descriptors owned by that class. Class objects (instances of `type` or any metaclass), and members defined in C by builtin or extension types, retain exactly v1’s declared-slot handling; interpreter metadata is not added as program state. Copied C member descriptors are not Python slots. These Python member slots follow reverse MRO (base before derived), in each owner's class-dictionary order (the order of actual member descriptors); then instance-dictionary entries follow insertion order. A field has `p` for positional or `n` followed by a length-prefixed name, then `v` and its encoded value, or `u` for an unset member slot. Each unset slot consumes one walk node. Real member slots omitted by an edited declaration and their subtrees consume nodes as they are read. `__weakref__` and `__dict__` declarations are not slots. Replaced non-member descriptors are not invoked or read. An in-place change to `__slots__` does not hide an existing member descriptor. The existing preview reader still uses the declared slots. Only signature reading includes unset slots; previews and stored detail use the existing reader.
- Other supported kinds retain their existing structural information: classes use `C` and their length-prefixed identity, functions and builtin functions use `Y` and module/qualified name, decimal uses `D` and its canonical string, datetime/date/time and timedelta use `M` and subtype `D`/`d`/`T`/`t`. Dates encode year (u16), month and day (u8). Times encode hour, minute, second (u8) and microseconds (u32), followed by `n` for no UTC offset or `z` and the signed 64-bit offset in microseconds. Datetime combines date and time fields. Timedelta encodes signed 64-bit days and unsigned 32-bit seconds and microseconds. These preserve the information in the former ISO strings, including offsets and excluding `fold` unless it changes the offset. Range uses `R` followed by the three encoded integer components. Ellipsis is `E`, NotImplemented is `X`, unreadable partial values are `?` and the length-prefixed identity. Bound methods are `m`, their function value and length-prefixed receiver type. Partials are `P`, their function, arguments, a count of sorted keyword names and their name/value pairs.

Text payloads and object fields use the existing redaction policy. A secret stops the walk with `redacted`. Redaction decisions on values are evaluated by the existing policy. Value fingerprint caches invalidate when the policy changes. The walk charges every value it reads and each unset slot; its counts match v1 where it reads the same fields. Existing sketch triggering and sketch computation are retained.

Version-2 runs stored `signature_version: 2` in their invocation; current runs store v3 as specified below. Missing versions mean v1. A previous recording with a different signature version is not used for comparison, and the run reports the mismatch.

Immutable fingerprint reuse is scoped to the effective node budget and redaction policy. Lifting the comparison ceiling applies to the current execution context. Concurrent threads retain their own ceiling. These policies do not alter the v2 encoding.

Each fingerprint result carries its own visited count, value type, status, ceiling outcome and normalization count. Size rows and work charges use this result. Process accounting adds deltas; native failure rollback subtracts only the failed attempt's counter changes.

Reader, capture and selection failures use the same redacting exception formatter. An exception whose message cannot be converted to text is disclosed with a message-unavailable placeholder.

## Format v3 (C2)

Format v3 supersedes v2 in this document. Existing tags and encodings remain
unless described below; runs now store `signature_version: 3`. A previous
v1 or v2 recording is not compared and the format mismatch is disclosed.

The walk does not invoke program callbacks. Exact `datetime.timezone` and
exact `zoneinfo.ZoneInfo` retain the offset encoding above. A datetime or
time with any other tzinfo writes its date/time components, then `o` and
one structural child containing that tzinfo's fields. It never calls that
object's `utcoffset`, `dst` or `tzname`. Its child consumes normal node budget.

An instance whose type's module is exactly `ldr` or begins `ldr.` is one
`L` length-prefixed qualname leaf, consuming one node. Its internal fields
are not user evidence. An exact module object named `ldr` or `ldr.*` is one
`V` length-prefixed module-name leaf. Similar prefixes such as `ldr_user`
remain ordinary user values. Class objects use the named-class leaf for
any metaclass, bypassing the metaclass's attribute hooks.

A function's non-string, non-None `__module__` is encoded with `y`, its
structural module child and an `n` length-prefixed qualname. Ordinary
string/None module identities retain `Y`. A partial whose keywords have
non-string keys writes `k` and the whole keyword dictionary instead
of sorting those keys; insertion order and each key/value are retained.
String-subclass keyword names retain their builtin string payload and sorted
name/value encoding; reading their values does not rehash the original keys.
These cases previously could execute user formatting or comparison code.

Type dispatch compares identities, never metaclass equality. Secret-name
checks use the builtin string payload without reading a program object's
`__class__`. Native delegation statistics are keyed by safe module/qualname
strings instead of hashing class objects. Container subclasses are read
through builtin base iterators; member slots and instance dictionaries use
only their concrete CPython descriptors. Properties and arbitrary
descriptors, custom attribute access, repr/str, iter/len, and comparison
hooks are not called. Exact Decimal's C string conversion and the exact
standard timezone implementations have no program override dispatch.

Even an exact standard timezone may hold a timedelta subclass. Offset days,
seconds and microseconds are read through timedelta's own member descriptors,
not through that subclass's properties.

Signature object reads use `PyObject_GenericGetDict` for physical dictionary
storage, rather than invoking an extension's arbitrary `__dict__` getset.
A C getset can call Python; its type alone is not a safety proof. The ctypes
C-API argument is explicitly wrapped so ctypes cannot consult a program
object's `__class__` during conversion. If an advertised virtual dictionary
has no readable physical storage, the object retains its readable fields
and writes trailing `q` after them, with partial status (`+`). Strict reads
return unsupported. This unreadable region is not called, guessed or
represented as complete empty state. Sketches include that unreadability.
This is part of the same format-v3 bump; it changes signature reading, not
the existing detail/preview reader's virtual-descriptor policy.

Class namespaces can also contain keys whose hashing/comparison is program
code. Signature metadata lookups use exact-string keys without comparing
those other keys; such a namespace makes the object layout or named-class identity partial (`q`),
while its readable physical fields are retained. Native refuses the unsafe
metadata-lookup path and delegates that node to the safe Python reader.
String-subclass names are read from their builtin payload, never through
custom formatting or encode methods. PyO3 classes identify their actual
module as `ldr._native`, so their instances obey the same `L` leaf rule.

Bulk homogeneous-container detection compares type identities without hashing
class objects. Own-module names are found by scanning exact-string dictionary
keys, without looking up against arbitrary colliding keys. Named-class identities
use the same UTF-8 surrogate-preserving encoding as other text. Strict reads of
uncertain class metadata return unsupported rather than a complete identity.
