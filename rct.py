#!/usr/bin/env python3
import queue, rctclient
import string, struct, socket, logging, time, selectors, threading, sys
from queue import Empty, Queue
from typing import List
from rctclient.frame import ReceiveFrame, SendFrame, make_frame
from rctclient.utils import decode_value
from rctclient.types import Command
from rctclient.registry import REGISTRY
from rctclient.exceptions import RctClientException, FrameCRCMismatch, FrameLengthExceeded, InvalidCommand
from paho.mqtt import client as mqtt_client
import random, argparse

SOCKET_TIMEOUT = 35 # seconds without any data from the RCT before the connection is dropped
MQTT_RETRY_DELAY = 5 # seconds to wait before reconnecting to the MQTT broker after a failure
SKIP_REPORT_INTERVAL = 60 # seconds, parser errors are summarized instead of logged one by one

def write_dump(dump, data: bytes):
    """Appends one received chunk as record (time as float64, length as uint32, data), to be replayed with --replay."""
    dump.write(struct.pack('>dI', time.time(), len(data)) + data)
    dump.flush()

def read_dump(path: str) -> List:
    chunks = []
    with open(path, 'rb') as f:
        while header := f.read(12):
            _, length = struct.unpack('>dI', header)
            chunks.append(f.read(length))
    return chunks

class SocketThread(threading.Thread):
    def __init__(self, host: string, port: int, receive_queue: Queue, requested_frames : List, dump = None) -> None:
        super().__init__(group=None, target=self.worker, name="SocketThread", daemon=False)
        self.alive = threading.Event()
        self.alive.set()
        self.host = host
        self.port = port
        self.receive_queue = receive_queue
        self.requested_frames = requested_frames
        self.dump = dump # optional binary file, see write_dump()
        self.connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.selector = selectors.DefaultSelector()
        logging.info(f"{self.name} created")

    def worker(self):
        logging.info(f"{self.name} connecting to {self.host}:{self.port}")
        try:
            self.selector.register(fileobj = self.connection, events = selectors.EVENT_READ | selectors.EVENT_WRITE, data = self.selector_callback)
            self.connection.connect((self.host, self.port))
            logging.info(f"{self.name} connected")
            while self.alive.is_set():
                selects = self.selector.select(timeout=SOCKET_TIMEOUT)
                if not selects:
                    raise TimeoutError(f"{self.name} socket timeout, no data within {SOCKET_TIMEOUT} seconds")
                for key, mask in selects:
                    callback = key.data
                    callback(key.fileobj, mask)
        except ConnectionAbortedError as ex:
            # the RCT closes the connection on its own roughly every 5 minutes, this is expected
            logging.info(f"{self.name} {ex}")
        except (ValueError, OSError, TimeoutError) as ex:
            logging.warning(f"{self.name} exception: {ex}")
        finally:
            logging.info(f"{self.name} shutting down")
            self.alive.clear()
            self.connection.close()
            self.selector.close()

    def selector_callback(self, connection, mask):
        if mask & selectors.EVENT_READ:
            if data := connection.recv(4096):
                logging.debug(f"{self.name} read {len(data)} bytes")
                if self.dump:
                    write_dump(self.dump, data)
                self.receive_queue.put(data)
            else:
                raise ConnectionAbortedError("connection closed by peer")
        
        if mask & selectors.EVENT_WRITE:
            while self.requested_frames:
                frame = self.requested_frames.pop()
                logging.info(f"{self.name} requesting frame {frame}")
                connection.send(frame)
            logging.info(f"{self.name} nothing more to send, re-register without write")
            self.selector.unregister(fileobj = connection)
            self.selector.register(fileobj = connection, events = selectors.EVENT_READ, data = self.selector_callback)

    def write(self, connection, mask):
        logging.info("ready to write")

    def join(self, timeout=None):
        self.alive.clear()
        threading.Thread.join(self, timeout)

class ParserThread(threading.Thread):
    def __init__(self, receive_queue: Queue, result_queue: Queue) -> None:
        super().__init__(group=None, target=self.worker, name="ParserThread", daemon=False)
        self.alive = threading.Event()
        self.alive.set()
        self.receive_queue = receive_queue
        self.result_queue = result_queue
        self.receive_frame = ReceiveFrame()
        self.parse_buffer = b''
        self.error_count = 0
        self.reset_requested = threading.Event()
        self.unknown_ids = set()
        self.skipped_frames = 0
        self.skipped_reason = ''
        self.dropped_values = 0
        self.last_skip_report = time.monotonic()
        logging.info(f"{self.name} created")

    def worker(self):
        logging.info(f"{self.name} starting to parse data")
        while self.alive.is_set():
            if self.reset_requested.is_set():
                self.reset()
            self.fill_buffer()
            self.parse()
            self.report_skipped()
        logging.info(f"{self.name} shutting down")

    def request_reset(self):
        """Thread safe: drop partial frame and buffered data, e.g. after the connection to the RCT was lost."""
        self.reset_requested.set()

    def reset(self):
        self.reset_requested.clear()
        self.parse_buffer = b''
        self.receive_frame = ReceiveFrame()
        self.error_count = 0
        try:
            while True:
                self.receive_queue.get_nowait()
                self.receive_queue.task_done()
        except Empty:
            pass
        logging.info(f"{self.name} reset parser state")

    def skip_frame(self, reason: str):
        self.skipped_frames += 1
        self.skipped_reason = reason
        logging.debug(f"{self.name} skipping frame: {reason}")

    def report_skipped(self):
        now = time.monotonic()
        if now - self.last_skip_report < SKIP_REPORT_INTERVAL:
            return
        if self.skipped_frames:
            logging.warning(f"{self.name} skipped {self.skipped_frames} broken frames in the last {int(now - self.last_skip_report)}s, last reason: {self.skipped_reason}")
            self.skipped_frames = 0
        if self.dropped_values:
            logging.warning(f"{self.name} result queue full, dropped {self.dropped_values} values in the last {int(now - self.last_skip_report)}s")
            self.dropped_values = 0
        self.last_skip_report = now

    def fill_buffer(self):
        if(len(self.parse_buffer) == 0):
            try:
                self.parse_buffer = self.receive_queue.get(block=True, timeout=1)
                self.receive_queue.task_done()
                logging.debug(f"{self.name} consumed new entry from queue: {len(self.parse_buffer)}")
            except Empty:
                pass

    def parse(self):
        try:
            if(len(self.parse_buffer)):
                self.parse_buffer = self.parse_buffer[self.receive_frame.consume(self.parse_buffer):]
                if self.receive_frame.complete():
                    logging.debug(f"{self.name} completed frame '{self.receive_frame.data}' with id '{self.receive_frame.id}'")
                    self.decodeFrame()
                    self.error_count = 0
                    logging.debug(f"{self.name} remaining lenght in buffer '{len(self.parse_buffer)}'")
                    self.receive_frame = ReceiveFrame()
                else:
                    # a frame split across two TCP reads is normal, the frame object keeps its state
                    self.error_count += 1
                    logging.debug(f"{self.name} incomplete frame #{self.error_count}, remaining lenght in buffer {len(self.parse_buffer)}")
                    if(self.error_count > 100):
                        logging.warning(f"{self.name} received 100 incomplete frames, will restart parser")
                        self.alive.clear()
        except (FrameCRCMismatch, FrameLengthExceeded, InvalidCommand) as ex:
            self.skip_frame(str(ex))
            self.receive_frame = ReceiveFrame()
            # drop everything the failed frame consumed, otherwise the same bytes are parsed again
            # and start tokens inside the payload produce a cascade of follow-up errors
            self.parse_buffer = self.parse_buffer[max(ex.consumed_bytes, 1):]

    def decodeFrame(self):
        try:
            oinfo = REGISTRY.get_by_id(self.receive_frame.id)
            value = decode_value(oinfo.response_data_type, self.receive_frame.data)
            logging.debug(f"{self.name} new value: {oinfo.name:>50} = {value}")
            self.result_queue.put_nowait((oinfo.name, value))
        except (RctClientException, KeyError, struct.error) as ex:
            # the RCT also sends frames we never asked for (firmware, device name, ...) that are not in the registry
            if self.receive_frame.id not in self.unknown_ids:
                self.unknown_ids.add(self.receive_frame.id)
                logging.info(f"{self.name} cannot decode id {self.receive_frame.id:#x} ({ex!r}), ignoring further frames with this id")
            else:
                logging.debug(f"{self.name} could not decode frame '{self.receive_frame}', exception is {ex}")
        except queue.Full:
            self.dropped_values += 1
            logging.debug(f"{self.name} result queue full, dropping value for id {self.receive_frame.id:#x}")
    
    def join(self, timeout=None):
        self.alive.clear()
        threading.Thread.join(self, timeout)

class MQTTThread(threading.Thread):
    last_warning = float('-inf') # shared by all instances, the thread is recreated on every failure
    def __init__(self, result_queue: Queue, host : string, port : int = 1883, base_topic : string = "devices/rctPower/") -> None:
        super().__init__(group=None, target=self.worker, name="MQTTThread", daemon=False)
        self.alive = threading.Event()
        self.alive.set()
        self.result_queue = result_queue
        self.host = host
        self.port = port
        self.base_topic = base_topic
        self.failed = False
        logging.info(f"{self.name} created")

    def on_disconnect(self, client, userdata, rc):
        # paho keeps is_connected() True after the broker went away, so this callback is the only reliable signal
        if self.alive.is_set():
            logging.warning(f"{self.name} lost connection to broker (rc={rc})")
            self.failed = True
            self.alive.clear()

    def discard_stale_values(self):
        """Values queued while the broker was away are outdated, openHAB should only see current ones."""
        discarded = 0
        try:
            while True:
                self.result_queue.get_nowait()
                self.result_queue.task_done()
                discarded += 1
        except Empty:
            pass
        if discarded:
            logging.info(f"{self.name} discarded {discarded} stale values queued before the connection was established")

    def worker(self):
        self.client = mqtt_client.Client(f'python-rct-py-{random.randint(0, 1000)}')
        self.client.on_disconnect = self.on_disconnect
        logging.info(f"{self.name} connecting to broker at {self.host}:{self.port}")
        try:
            self.client.connect(self.host, self.port)
            self.discard_stale_values()
            logging.info(f"{self.name} connected to broker, ready to publish data")
            while self.alive.is_set():
                self.client.loop()

                try:
                    topic, data = self.result_queue.get(block=True, timeout=1)
                    self.result_queue.task_done()
                    logging.debug(f"{self.name} publishing '{self.base_topic}{topic}' '{data}'")
                    info = self.client.publish(f"{self.base_topic}{topic}",f"{data}")
                    if info.rc != mqtt_client.MQTT_ERR_SUCCESS:
                        raise ConnectionError(f"publish failed with rc={info.rc}")
                except Empty:
                    pass
                except ValueError as ex:
                    logging.warning(f"{self.name} error publishing '{self.base_topic}{topic}' '{data}': {ex}")
        except (OSError, TimeoutError, socket.timeout) as ex:
            # OSError also covers ConnectionRefusedError while the broker restarts
            # retries every few seconds while the broker is down: warn once per report interval only
            now = time.monotonic()
            if now - MQTTThread.last_warning >= SKIP_REPORT_INTERVAL:
                MQTTThread.last_warning = now
                logging.warning(f"{self.name} exception: {ex} (retrying every {MQTT_RETRY_DELAY}s, further errors are only logged at debug level)")
            else:
                logging.debug(f"{self.name} exception: {ex}")
            self.failed = True
        finally:
            logging.info(f"{self.name} shutting down")
            self.alive.clear()
            try:
                self.client.disconnect()
            except OSError:
                pass
            if self.failed:
                # the main loop recreates this thread, give the broker time to come back
                time.sleep(MQTT_RETRY_DELAY)

    def join(self, timeout=None):
        self.alive.clear()
        threading.Thread.join(self, timeout)

class LogSinkThread(threading.Thread):
    """Dry-run replacement for MQTTThread: logs what would be published, without connecting to a broker."""
    def __init__(self, result_queue: Queue, base_topic : str = "devices/rctPower/") -> None:
        super().__init__(group=None, target=self.worker, name="LogSinkThread", daemon=False)
        self.alive = threading.Event()
        self.alive.set()
        self.result_queue = result_queue
        self.base_topic = base_topic
        logging.info(f"{self.name} created")

    def worker(self):
        while self.alive.is_set():
            try:
                topic, data = self.result_queue.get(block=True, timeout=1)
                self.result_queue.task_done()
                logging.info(f"{self.name} would publish '{self.base_topic}{topic}' = '{data}'")
            except Empty:
                pass
        logging.info(f"{self.name} shutting down")

    def join(self, timeout=None):
        self.alive.clear()
        threading.Thread.join(self, timeout)

class RctParser:
    def __init__(self, hostRCT: str, hostMQTT: str, base_topic : str, portRCT: int = 8899, portMQTT: int = 1883, dry_run: bool = False, sample: bool = False, dump_file: str = None, replay_chunks: List = None):
        # call parameters
        assert hostRCT, "hostRCT may not be empty"
        assert hostMQTT, "hostMQTT may not be empty"
        assert base_topic, "base_topic may not be empty"
        self.hostRCT = hostRCT
        self.portRCT = portRCT
        self.hostMQTT = hostMQTT
        self.portMQTT = portMQTT
        self.base_topic = base_topic
        self.dry_run = dry_run # log values instead of publishing them to MQTT
        self.sample = sample # parse sample data instead of connecting to the RCT, exits when done
        self.replay_chunks = replay_chunks # chunks from a --dump file to use instead of the built-in sample
        self.dump = open(dump_file, 'ab') if dump_file else None # raw received data for later analysis

        # inter thread communication
        self.requested_frames = []
        self.receive_queue = Queue(maxsize=100)
        self.result_queue = Queue(maxsize=100)
        # threads created in check_threads
        self.socket_thread = None
        self.parser_thread = None
        self.mqtt_thread = None
        self.sample_injected = False

    def run(self):
        while True:
            try:
                self.check_threads()
                time.sleep(0.2)
                if self.sample and self.sample_done():
                    time.sleep(0.5) # give the output thread time to log the last value
                    self.stop()
                    return
            except KeyboardInterrupt:
                self.stop()
                sys.exit()

    def sample_done(self):
        return (self.parser_thread is not None and not self.parser_thread.parse_buffer
                and self.receive_queue.unfinished_tasks == 0 and self.result_queue.unfinished_tasks == 0)

    def stop(self):
        for thread in (self.socket_thread, self.parser_thread, self.mqtt_thread):
            if thread:
                thread.join()
        if self.dump:
            self.dump.close()

    def inject_sample_data(self):
        exampleData = b'\x00+\x05\x14y$\xab\xd90065B4000000\x00\x00\x00\x00s\x83\x00+\x05\x08K\xc0\xf9tF\x19\xc0\x00\x93\xa1\x00+\x05\x08q\xe1\x0bQB\\l\xe6Z\xde\x00+\x05\x08n\x1c[xB\\\x84F\x87\x97\x00+\x05\x08\xb9\x92\x8cQB]\x13\xcb\xd5O\x00+\x05\x08$\x15\x0b\x85\x00\x00\x00\x00\xf2J\x00+\x05\x08\xdb--i\xaeC%\x81=\xcb\x17\x00+\x05\x08!\x96\x1bX=qD\x80oD\x00+\x05\x08\n\xfd\xd6\xcf=3\xd8z\xeb\x85\x00+\x05\x08\xc0\xdf)x\x00\x00\x00\x00\xa8!\x00+\x05\x08Os]\x10A\xf6\xa1\xad@\x18\x00+\x05\x08\xdf\ns\\\x00\x00\x00\x00\x03\xba\x00+\x05\x08\x1e_\xcap\x00\x00\x00\x00\xec\xd9\x00+\x05\x088\x1b\x8b\xf9\x00\x00\x00\x00\xaeL\x00+\x05\x08Up@\x1bEX\x84\x0b\xcc9\x00+\x05\x08\xa9\x038\x80E,M\xabS\xa5\x00+\x05\x08e\xee\xd1\x1bB\x02\x00\x00\x01\xfe\x00+\x05\x1c\x16\xa1\xf8D\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\xb1\t\x00+\x05\x08@\x0f\x01[\x00\x00\x00\x00\xca\xe2\x00+\x05\x08\x95\x990\xbf?\x00\x00\x00\xa9?\x00+\x05\x08\x90*\xfa\xfb\x00\x00\x00\x00\x93,\x00+\x05\x08\xb2\x989]C\x9f\xb1\xfa\xa0e\x00+\x05\x08[\xb8\x07ZC\x9e\x8f3v\x97\x00+\x05\x08\xdb\x11\x85[B\xa7\xc3A\xab\x10\x00+\x05\x08\x0c\xb5\xd2\x1bB\xaa(/\xf4\xe8\x00+\x05\x08\xa5\x9c\x84(\x00\x00\x00\x00\xd2\x10\x00+\x05\x08\x7f\x81=s\x00\x00\x00\x00\xe2{\x00+\x05\x08\xf4s\xbc^F\x19\xc0\x00\xbc\xc3\x00+\x05\x08D\xd4\xc53\xc9\x95\x13\x8f\x89\xf3\x00+\x05\x08b\xfb\xe7\xdcG\'[\xb6\xba\x10\x00+\x05\x08\x1a\xc8z\xa0D\x88\x9f\xdb\xeei\x00+\x05\x08\xef\xf4\xb57I\x0e\xf7\x0cS\xb4\x00+\x05\x08\x89\xee>\xb5>z\xab`\x1aK\x00+\x05\x08e\x0c\x1e\xd7>z\x97\xd1\x9c\x90\x00+\x05\x08\x92\xbch-+>\x80\xb4\xfbj\x7f\x00+\x05\x08\xcf\x050\x85Cg\xa1\xdb0k\x00+\x05\x08T\xb4hNCg\xcey@\xc9\x00+\x05\x08%E\xe2--Ce\xd3\x9bC\xe0\x00+\x05\x08\x91a|XDh\x13\x8a/\x0e\x00+\x05\x08\x1cJf_BG\xe7\\\xa3\xb0\x00+\x05\x08\xfcrJ\x9eIY\xc5l\xae\x01\x00+\x05\x08h\xee\xfd=I]\xb4\xf5\xad\xd3\x00+\x05\x08\xb1\xefg\xceI\xd7T4\xc68\x00+\x05\x08\xbdU\x90_Gi.\xee\xc9\x92\x00+\x05\x08*\xe7\x03\xf2F\xec\x0cl "\x00+\x05\x08\xfb\xf3\xce\x97F\xef\xbe\x17\x83\x92\x00+\x05\x08\xb9\xa0&\xf9\x00\x00\x00\x00\x02.\x00+\x05\x08<\x87\xc4\xf5\xc7/D\x19A\x9e\x00+\x05\x08\x86}\xef}D\x91\xd5\xf5\xd5\\\x00+\x05\x08/<\x1d}Fy\xe5\x8e[\\\x00+\x05\x08\xe9\xbb\xf6\xe4\x00\x00\x00\x004\x8a\x00+\x05\x08\xf7\x9dA\xd9A\xfeI:\x86\xb3'
        # blocking put, the ParserThread has to be running to drain the queue
        for chunk in (self.replay_chunks or [exampleData]):
            self.receive_queue.put(chunk)

    def check_threads(self):
        if self.sample:
            pass
        elif self.socket_thread:
            if self.socket_thread.is_alive() == False:
                logging.info("SocketThread died")
                self.socket_thread.join()
                self.socket_thread = None
                # the next connection starts with a fresh frame, don't glue it to the rest of the old one
                if self.parser_thread:
                    self.parser_thread.request_reset()
                # sleep some time to avoid DOSing the RCT hardware
                time.sleep(10)
        else:
            logging.info("Create new SocketThread")
            self.socket_thread = SocketThread(host=self.hostRCT, port=self.portRCT, receive_queue=self.receive_queue, requested_frames=self.requested_frames.copy(), dump=self.dump)
            self.socket_thread.start()

        if self.parser_thread:
            if self.parser_thread.is_alive() == False:
                logging.info("ParserThread died")
                self.parser_thread.join()
                self.parser_thread = None
        else:
            logging.info("Create new ParserThread")
            self.parser_thread = ParserThread(receive_queue=self.receive_queue, result_queue=self.result_queue)
            self.parser_thread.start()

        if self.mqtt_thread:
            if self.mqtt_thread.is_alive() == False:
                logging.info("MQTTThread died")
                self.mqtt_thread.join()
                self.mqtt_thread = None
        else:
            if self.dry_run:
                logging.info("Create new LogSinkThread (dry run, nothing is sent to MQTT)")
                self.mqtt_thread = LogSinkThread(result_queue=self.result_queue, base_topic=self.base_topic)
            else:
                logging.info("Create new MQTTThread")
                self.mqtt_thread = MQTTThread(result_queue=self.result_queue, host=self.hostMQTT, port=self.portMQTT, base_topic=self.base_topic)
            self.mqtt_thread.start()

        if self.sample and not self.sample_injected:
            self.sample_injected = True
            self.inject_sample_data()

    def request_frame(self, frame_name : str):
        try:
            oid = REGISTRY.get_by_name(frame_name)
            # READ_PERIODICALLY = 0x08 (available in rctclient>0.3)
            self.requested_frames.append(make_frame(command=0x08, id=oid.object_id))
            logging.info(f"Added frame to request list '{frame_name}'")
        except KeyError:
            logging.warning(f"Could not get ID for frame_name '{frame_name}'")

def main():
    args = argparse.ArgumentParser(description="Reads values from a RCT Power inverter and publishes them to MQTT")
    args.add_argument("--rct-host", default="192.0.2.10")
    args.add_argument("--rct-port", type=int, default=8899)
    args.add_argument("--mqtt-host", default="127.0.0.1")
    args.add_argument("--mqtt-port", type=int, default=1883)
    args.add_argument("--base-topic", default="devices/rctPower/")
    args.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="default: WARNING, INFO with --dry-run/--sample")
    args.add_argument("--dry-run", action="store_true", help="connect to the RCT but only log the values instead of publishing to MQTT")
    args.add_argument("--dump", metavar="FILE", help="additionally write the raw received data to FILE (for --replay)")
    args.add_argument("--replay", metavar="FILE", help="parse a file written by --dump instead of connecting to the RCT (implies --sample)")
    args.add_argument("--sample", action="store_true", help="parse built-in sample data (implies --dry-run, no network access) and exit")
    args = args.parse_args()
    sample = args.sample or bool(args.replay)
    dry_run = args.dry_run or sample
    level = args.log_level or ("INFO" if dry_run else "WARNING")
    logging.basicConfig(format='%(asctime)s %(levelname)-3s [%(filename)s:%(lineno)d] %(message)s', level=level)
    parser = RctParser(hostRCT = args.rct_host, hostMQTT = args.mqtt_host, base_topic = args.base_topic,
                       portRCT = args.rct_port, portMQTT = args.mqtt_port, dry_run = dry_run, sample = sample,
                       dump_file = args.dump, replay_chunks = read_dump(args.replay) if args.replay else None)

    parser.request_frame("g_sync.p_acc_lp")         # Battery power [W]
    parser.request_frame("g_sync.p_ac_sum_lp")      # AC power [W]
    parser.request_frame("g_sync.p_ac_sc[2]")       # Grid power phase 3 [W]
    parser.request_frame("g_sync.p_ac_sc[1]")       # Grid power phase 2 [W]
    parser.request_frame("g_sync.p_ac_sc[0]")       # Grid power phase 1 [W]
    parser.request_frame("g_sync.p_ac_sc_sum")      # Grid power (ext. sensors) [W]
    parser.request_frame("g_sync.p_ac_load[2]")     # Load household phase 3 [W]
    parser.request_frame("g_sync.p_ac_load[1]")     # Load household phase 2 [W]
    parser.request_frame("g_sync.p_ac_load[0]")     # Load household phase 1 [W]
    parser.request_frame("g_sync.p_ac_load_sum_lp") # Load household [W]
    parser.request_frame("g_sync.p_ac_grid_sum_lp") # Total grid power [W]
    parser.request_frame("dc_conv.dc_conv_struct[1].p_dc_lp") # Solar generator B power [W]
    parser.request_frame("dc_conv.dc_conv_struct[0].p_dc_lp") # Solar generator A power [W]
    parser.request_frame("battery.soc")             # SOC (State of charge)

    #parser.inject_sample_data()
    parser.run()

if __name__ == "__main__":
    main()
