import socket, sys, threading, time, unittest
from pathlib import Path
from queue import Queue

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rct


class FakeBroker:
    """Minimal MQTT 3.1.1 broker: accepts connections, answers CONNECT and records QoS 0 PUBLISH packets."""
    def __init__(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        self.published = []
        self.connections = 0
        self.conn = None
        threading.Thread(target=self.accept_loop, daemon=True).start()

    def accept_loop(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.conn = conn
            self.connections += 1
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def read_exact(self, conn, n):
        data = b''
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def serve(self, conn):
        try:
            while True:
                first = self.read_exact(conn, 1)[0]
                length, shift = 0, 0
                while True:
                    byte = self.read_exact(conn, 1)[0]
                    length |= (byte & 0x7F) << shift
                    shift += 7
                    if not byte & 0x80:
                        break
                body = self.read_exact(conn, length)
                kind = first >> 4
                if kind == 1:   # CONNECT
                    conn.sendall(b'\x20\x02\x00\x00')
                elif kind == 3: # PUBLISH
                    topic_len = int.from_bytes(body[:2], 'big')
                    self.published.append((body[2:2 + topic_len].decode(), body[2 + topic_len:].decode()))
                elif kind == 12: # PINGREQ
                    conn.sendall(b'\xd0\x00')
        except (ConnectionError, OSError):
            pass

    def drop_connection(self):
        """Simulates a broker restart as seen by the client."""
        self.conn.shutdown(socket.SHUT_RDWR)
        self.conn.close()

    def close(self):
        self.server.close()


def wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class MqttThreadTest(unittest.TestCase):
    def setUp(self):
        self.broker = FakeBroker()
        self.results = Queue(maxsize=100)
        self.threads = []
        self.saved_delay = rct.MQTT_RETRY_DELAY
        rct.MQTT_RETRY_DELAY = 0.1

    def tearDown(self):
        rct.MQTT_RETRY_DELAY = self.saved_delay
        for thread in self.threads:
            thread.join()
        self.broker.close()

    def start_thread(self):
        thread = rct.MQTTThread(result_queue=self.results, host="127.0.0.1", port=self.broker.port, base_topic="test/")
        self.threads.append(thread)
        thread.start()
        return thread

    def test_publishes_values(self):
        self.start_thread()
        self.assertTrue(wait_for(lambda: self.broker.connections == 1))
        self.results.put(("battery.soc", 0.5))
        self.assertTrue(wait_for(lambda: self.broker.published))
        self.assertEqual(self.broker.published, [("test/battery.soc", "0.5")])

    def test_thread_ends_when_broker_drops_connection(self):
        # regression: paho's is_connected() stays True, the old thread kept running and silently lost every value
        thread = self.start_thread()
        self.assertTrue(wait_for(lambda: self.broker.connections == 1))
        self.broker.drop_connection()
        self.assertTrue(wait_for(lambda: not thread.is_alive()), "MQTTThread did not notice the lost connection")
        self.assertTrue(thread.failed)

    def test_new_thread_reconnects_and_publishes(self):
        first = self.start_thread()
        self.assertTrue(wait_for(lambda: self.broker.connections == 1))
        self.broker.drop_connection()
        self.assertTrue(wait_for(lambda: not first.is_alive()))
        self.start_thread()
        self.assertTrue(wait_for(lambda: self.broker.connections == 2))
        self.results.put(("battery.soc", 0.7))
        self.assertTrue(wait_for(lambda: self.broker.published))
        self.assertEqual(self.broker.published, [("test/battery.soc", "0.7")])

    def test_stale_values_are_discarded_on_connect(self):
        self.results.put(("old.value", 1))
        self.results.put(("old.value", 2))
        thread = rct.MQTTThread(result_queue=self.results, host="127.0.0.1", port=self.broker.port, base_topic="test/")
        thread.discard_stale_values()
        self.assertTrue(self.results.empty())
        self.assertEqual(self.results.unfinished_tasks, 0)

    def test_refused_connection_is_retried_by_next_thread(self):
        port = self.broker.port
        self.broker.close()
        thread = rct.MQTTThread(result_queue=self.results, host="127.0.0.1", port=port, base_topic="test/")
        self.threads.append(thread)
        thread.start()
        self.assertTrue(wait_for(lambda: not thread.is_alive()), "MQTTThread should end after Connection refused")
        self.assertTrue(thread.failed)


if __name__ == "__main__":
    unittest.main()
