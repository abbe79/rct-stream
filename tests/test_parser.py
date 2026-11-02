import re, sys, unittest
from pathlib import Path
from queue import Queue

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rct

# the sample data of inject_sample_data(), read from the source to avoid duplicating it
SAMPLE = eval(re.search(r"exampleData = (b'.*')\n", Path(rct.__file__).read_text()).group(1))


FRAMES = 52 # frames in the sample data


def run_parser(chunks):
    """Feeds chunks to a ParserThread (not started) and returns (values, skipped frames)."""
    results = Queue()
    parser = rct.ParserThread(receive_queue=Queue(), result_queue=results)
    for chunk in chunks:
        parser.parse_buffer = chunk
        while parser.parse_buffer:
            parser.parse()
    values = []
    while not results.empty():
        values.append(results.get())
    return values, parser.skipped_frames


class ParserTest(unittest.TestCase):
    def test_sample_clean(self):
        values, skipped = run_parser([SAMPLE])
        self.assertEqual(skipped, 0)
        self.assertEqual(len(values), FRAMES)

    def test_frames_split_across_reads(self):
        chunks = [SAMPLE[i:i + 7] for i in range(0, len(SAMPLE), 7)]
        values, skipped = run_parser(chunks)
        self.assertEqual(skipped, 0)
        self.assertEqual(len(values), FRAMES)

    def test_corrupt_frame_costs_one_frame(self):
        # flip a payload byte in the middle of the stream -> exactly one CRC mismatch, all other frames survive
        corrupt = bytearray(SAMPLE)
        corrupt[200] ^= 0xFF
        values, skipped = run_parser([bytes(corrupt)])
        self.assertEqual(skipped, 1)
        self.assertEqual(len(values), FRAMES - 1)

    def test_reset_drops_partial_frame(self):
        results = Queue()
        parser = rct.ParserThread(receive_queue=Queue(), result_queue=results)
        parser.parse_buffer = SAMPLE[:10]
        while parser.parse_buffer:
            parser.parse()
        parser.reset()
        self.assertEqual(parser.parse_buffer, b'')
        parser.parse_buffer = SAMPLE
        while parser.parse_buffer:
            parser.parse()
        self.assertEqual(parser.skipped_frames, 0)
        self.assertEqual(results.qsize(), FRAMES)


if __name__ == "__main__":
    unittest.main()
