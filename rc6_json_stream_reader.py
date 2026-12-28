"""Bounded incremental JSON document decoding."""
import json
import re
import sys

def document_metadata_decoder(*, share_keys=True):
    """Share only equal immutable metadata in decoded rows, per read."""
    pool, charged = {}, 0
    keys, key_bytes = {}, 0
    names = ('session', 'strategy_id', 'strategy_version', 'configuration_fingerprint',
             'registry_sha256', 'family', 'currency', 'channel', 'market', 'settlement')
    def share(value):
        nonlocal charged
        if type(value) is not str or len(value) > 1024:
            return value
        prior = pool.get(value)
        if prior is not None:
            return prior
        cost = sys.getsizeof(value)+128
        if len(pool) < 1024 and charged+cost <= 128*1024:
            pool[value] = value
            charged += cost
        return value
    def decode(value):
        nonlocal key_bytes
        # The stdlib scanner memoizes keys within one document. Incremental
        # record decoding must preserve that bounded sharing across blocks.
        if share_keys:
            replacements = False
            for key in value:
                if key in keys:
                    replacements |= keys[key] is not key
                elif len(key) <= 128 and len(key) != 64 and len(keys) < 512 and key_bytes+len(key)+128 <= 65536:
                    keys[key] = key
                    key_bytes += len(key)+128
            if replacements:
                value = {keys.get(key, key): item for key, item in value.items()}
        if 'session' in value and 'strategy_id' in value:
            for name in names:
                if name in value:
                    value[name] = share(value[name])
            identity = value.get('identity')
            if type(identity) is list and len(identity) == 5:
                for index in range(1, 5):
                    identity[index] = share(identity[index])
        elif type(value.get('CATALOG_READY')) is str:
            for key, item in value.items():
                value[key] = share(item)
        return value
    return decode


class _JSONBlocks:
    """Decode actual role bytes without a document-sized bytes/text duplicate.

    Complete bounded records use the stdlib C scanner. Larger containers are
    traversed incrementally; strings and numbers retain normal JSON semantics.
    No encoded content cache, skipped field or new scalar-size limit exists.
    """
    def __init__(self, chunks, hook):
        self.chunks = iter(chunks)
        self.buffer, self.position, self.eof = '', 0, False
        self.hook = hook
        self.decoder = json.JSONDecoder(object_hook=hook)

    def more(self):
        if self.eof:
            return False
        try:
            part = next(self.chunks)
        except StopIteration:
            self.eof = True
            return False
        self.buffer = self.buffer[self.position:]+(part if type(part) is str else part.decode('ascii'))
        self.position = 0
        return True

    def peek(self):
        while True:
            while self.position < len(self.buffer):
                char = self.buffer[self.position]
                if char not in ' \t\r\n':
                    return char
                self.position += 1
            if not self.more():
                return ''

    def take(self, char):
        if self.peek() != char:
            raise ValueError('JSON_STREAM_SYNTAX')
        self.position += 1

    def value(self):
        char = self.peek()
        if not char:
            raise ValueError('JSON_STREAM_TRUNCATED')
        if char not in '{["':
            return self.scalar()
        while True:
            try:
                result, end = self.decoder.raw_decode(self.buffer, self.position)
                if end == len(self.buffer) and char not in '{["' and self.more():
                    continue  # a number may continue in the next physical block
                self.position = end
                return result
            except json.JSONDecodeError:
                if char == '{':
                    return self.object()
                if char == '[':
                    return self.array()
                if char == '"':
                    return self.string()
                if not self.more():
                    raise ValueError('JSON_STREAM_SYNTAX') from None

    def scalar(self):
        scan = self.position
        while True:
            delimiter = re.search('[ \\t\\r\\n,\\]}:]', self.buffer[scan:])
            if delimiter is not None:
                end = scan+delimiter.start()
                break
            scan = len(self.buffer)-self.position
            if not self.more():
                end = len(self.buffer)
                break
        result, consumed = self.decoder.raw_decode(self.buffer, self.position)
        if consumed != end:
            raise ValueError('JSON_STREAM_SYNTAX')
        self.position = end
        return result

    def string(self):
        scan = self.position+1
        while True:
            end = self.buffer.find('"', scan)
            if end >= 0:
                before = end-1
                while before >= self.position and self.buffer[before] == '\\':
                    before -= 1
                if (end-before-1) % 2 == 0:
                    result, self.position = self.decoder.raw_decode(self.buffer, self.position)
                    return result
                scan = end+1
                continue
            scan = len(self.buffer)-self.position
            if not self.more():
                raise ValueError('JSON_STREAM_SYNTAX')

    def object(self):
        self.take('{')
        result = {}
        if self.peek() != '}':
            while True:
                key = self.value()
                if type(key) is not str:
                    raise ValueError('JSON_STREAM_KEY')
                self.take(':')
                result[key] = self.value()
                if self.peek() == '}':
                    break
                self.take(',')
        self.take('}')
        return self.hook(result)

    def array(self):
        self.take('[')
        result = []
        if self.peek() != ']':
            while True:
                result.append(self.value())
                if self.peek() == ']':
                    break
                self.take(',')
        self.take(']')
        return result

    def read(self):
        value = self.value()
        if self.peek():
            raise ValueError('JSON_STREAM_TRAILING_DATA')
        return value
