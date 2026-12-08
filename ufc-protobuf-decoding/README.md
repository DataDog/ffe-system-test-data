# UFC Protobuf Decoding Vectors (`ufc-protobuf-decoding/`)

`decoding-vectors.json` defines which bytes a decoder of the rules-based
configuration protobuf accepts, and which bytes it rejects. The message is
`datadog.ffe.flagging.ufc.v1.FlagsConfiguration` of `ufc.proto`, the format of
`rules-resources/generated/*/ufc.pb`. Every SDK that decodes this protobuf with
its own decoder, without a protobuf library, runs these cases, so that all of
them accept and reject the same bytes.

The schema is `ufc.proto`. A copy is proposed in
[DataDog/dd-sdk-ios#3498](https://github.com/DataDog/dd-sdk-ios/pull/3498), at
`DatadogFlags/Protos/ufc.proto`.

The expected outcomes are those of SwiftProtobuf 1.41.0 with its default
decoding options, and the [rules](#rules) below are its rules. Other protobuf
libraries differ from it in both directions. For example, protobuf-java reads a
field header of up to 10 bytes in every message. `protoc --decode` (protobuf
C++) rejects some field headers of more than 5 bytes that this file accepts, and
counts nesting levels differently. A decoder must give the outcomes of this
file. If it is also compared with another library, that comparison must expect
different outcomes on the cases where the library differs from SwiftProtobuf.

## Format

```json
{
  "message": "datadog.ffe.flagging.ufc.v1.FlagsConfiguration",
  "reference": {"implementation": "SwiftProtobuf", "version": "1.41.0"},
  "cases": [
    {"name": "unknown group", "input": "c33e0801c43e", "expected": {"outcome": "accepted"}},
    {"name": "6-byte field header", "input": "9280808080000141", "expected": {"outcome": "rejected"}}
  ]
}
```

| Field | Type | Description |
|-------|------|-------------|
| `message` | string | The protobuf message that each input encodes |
| `reference` | object | The implementation and version that give the expected outcomes |
| `cases[].name` | string | Unique, human-readable case name |
| `cases[].input` | string | The encoded message, in lowercase hex. Inputs are distinct |
| `cases[].expected.outcome` | string | `accepted` or `rejected` |

The inputs use field number 1000 for unknown fields: no message of the schema
has it. For example, `c33e` is the start tag and `c43e` the end tag of an
unknown group with field number 1000.

## Running the cases

Decode each `input` as a `FlagsConfiguration` with the decoder that the SDK uses
for the rules endpoint response. `accepted` means the decoder returns a
configuration; `rejected` means it reports invalid data and returns no
configuration, not part of one. These cases do not check the decoded values.

## Rules

- **Unknown fields** of every wire type are skipped, so that a newer schema
  does not break an older SDK. This includes groups (wire types 3 and 4), which
  are skipped up to their matching end tag, with the fields and groups inside.
- **A known field with another wire type** is skipped like an unknown field, in
  every message and in map entries. For example, a repeated `uint32` field sent
  as `fixed32` is skipped.
- **Strings**, including map keys, must be valid UTF-8. `bytes` fields accept
  any bytes.
- **Field headers:** in a message, a field header is a varint of at most 5
  bytes. In a map entry (the headers of the entry's own fields, including
  unknown fields, but not the fields of the `Flag` it contains) and in a group
  (including its end tag), a field header can have up to 10 bytes, but its
  value must fit in 32 bits.
- **Field numbers** are 1 to 2^29 − 1. Field number 0 is rejected.
- **Wire types** 6 and 7 are rejected.
- **Varints** have at most 10 bytes.
- **Lengths:** a length-delimited field, and a packed run of varints, must end
  inside its message.
- **Groups:** an end tag without its start tag, a group without its end tag, a
  group that ends with the end tag of another group, and a group that ends
  after its enclosing message are rejected.
- **Nesting:** messages and groups are nested at most 100 levels deep. The
  configuration itself is level 1. A map entry does not count as a level.

## Changing a case

Confirm the outcome with SwiftProtobuf before you add or change a case. From a
dd-sdk-ios checkout that contains `tools/flags-protobuf-conformance` (added in
[DataDog/dd-sdk-ios#3557](https://github.com/DataDog/dd-sdk-ios/pull/3557)),
run:

```sh
swift run -c release -Xswiftc -enable-testing --package-path tools/flags-protobuf-conformance \
  flags-protobuf-conformance check-vectors /path/to/ffe-system-test-data/ufc-protobuf-decoding/decoding-vectors.json
```

The tool reports each case where SwiftProtobuf or the iOS decoder gives another
outcome. If only the iOS decoder differs, the iOS decoder has a bug, not the case.

## Validation

```sh
python3 ci/validate-ufc-protobuf-decoding.py
```

The validator checks only the format of the file. It does not decode the inputs
or confirm the outcomes.
