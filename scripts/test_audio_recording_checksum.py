"""Checks the recording statuses and segment ID checksums in the audio trace spec."""

import itertools
import json
from pathlib import Path
import re
import unittest
import zlib


SPEC = Path(__file__).resolve().parents[1] / (
    "skills/instrumentation-spec/references/features/audio-traces.md"
)


def checksum(ids):
    encoded = sorted(segment_id.encode("utf-8") for segment_id in ids)
    return zlib.crc32(b"".join(len(item).to_bytes(4, "big") + item for item in encoded))


def section(heading):
    """The text under a heading, including its subsections."""
    level = heading.index(" ")
    _, _, rest = SPEC.read_text(encoding="utf-8").partition(f"\n{heading}\n")
    if not rest:
        raise ValueError(f"missing section: {heading}")
    return re.split(rf"^#{{1,{level}}} ", rest, maxsplit=1, flags=re.MULTILINE)[0]


def published(text):
    """Checksums in the examples, which are all ten digits long."""
    return [int(value) for value in re.findall(r"\b\d{10}\b", text)]


class AudioRecordingChecksumTests(unittest.TestCase):
    def test_vectors_match_in_every_order(self):
        text = section("### `audio.recording.checksum`")
        vectors = json.loads(re.search(r"```json\n(.*?)```", text, flags=re.DOTALL).group(1))
        self.assertTrue(vectors)
        for vector in vectors:
            for ids in itertools.permutations(vector["ids"]):
                with self.subTest(case=vector["case"], ids=ids):
                    self.assertEqual(checksum(ids), vector["checksum"])

    def test_worked_example_bytes(self):
        text = section("### `audio.recording.checksum`")
        payload = bytes.fromhex(" ".join(re.findall(r"(?:\b[0-9a-f]{2} ){4,}[0-9a-f]{2}\b", text)))
        self.assertEqual(payload, b"\0\0\0\x06part-0\0\0\0\x06part-1")
        self.assertIn(zlib.crc32(payload), published(text.partition("```json")[0]))

    def test_examples_match_the_segments_they_show(self):
        trees = section("## Trace examples")
        self.assertEqual(published(trees), [checksum(["part-0"])] * trees.count("audio.segments: "))
        for heading in ("### `session`", "### `audio.recording.status`"):
            with self.subTest(heading=heading):
                text = section(heading)
                expected = checksum(set(re.findall(r"part-\d+", text)))
                self.assertEqual(set(published(text)), {expected})

    def test_delivery_example_goes_from_mismatch_to_match(self):
        text = section("#### Interpreting a recording")
        self.assertEqual(published(text), [checksum(["part-0", "part-1"]), checksum(["part-0"])])

    def test_status_examples_have_a_checksum_and_segments_only_when_final(self):
        examples = re.findall(r"```js\n(.*?)```", section("### `audio.recording.status`"), flags=re.DOTALL)
        statuses = [re.search(r'"audio\.recording\.status": "(\w+)"', example).group(1) for example in examples]
        self.assertEqual(sorted(statuses), ["empty", "failed", "final"])
        for status, example in zip(statuses, examples):
            with self.subTest(status=status):
                self.assertEqual('"audio.recording.checksum"' in example, status == "final")
                self.assertEqual('"audio.segments"' in example, status == "final")

    def test_type_definitions_list_the_same_statuses(self):
        definitions = re.findall(
            r'metadata\["audio\.recording\.status"\]\?: (.+)', SPEC.read_text(encoding="utf-8")
        )
        self.assertEqual(set(definitions), {'"final" | "empty" | "failed"'})


if __name__ == "__main__":
    unittest.main()
