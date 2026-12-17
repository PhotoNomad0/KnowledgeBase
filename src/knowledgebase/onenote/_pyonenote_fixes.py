"""Runtime fixes for pyOneNote 0.0.2 (Apache-2.0), applied once on import.

1. ObjectSpaceObjectStreamOfIDs.read() never advanced its cursor, so every object
   reference in a property set resolved to the first id in the stream.
2. PropertySet did not implement prtArrayOfPropertyValues (type 0x10) and built
   nested property sets (type 0x11) with missing arguments, so some files failed.
"""

import struct

from pyOneNote import FileNode as fn

_applied = False


def _read(self):
    res = None
    if self.head < len(self.body):
        res = self.body[self.head]
        self.head += 1
    return res


def _property_set_init(self, file, OIDs, OSIDs, ContextIDs, document):  # noqa: N803 - upstream names
    self.current = file.tell()
    (self.cProperties,) = struct.unpack("<H", file.read(2))
    self.rgPrids = [fn.PropertyID(file) for _ in range(self.cProperties)]
    self.indent = ""
    self.document = document
    self.current_revision = document.cur_revision
    self._formated_properties = None
    self.rgData = []
    for prid in self.rgPrids:
        t = prid.type
        if t == 0x1:
            self.rgData.append(None)
        elif t == 0x2:
            self.rgData.append(prid.boolValue)
        elif t == 0x3:
            self.rgData.append(struct.unpack("c", file.read(1))[0])
        elif t == 0x4:
            self.rgData.append(file.read(2))
        elif t == 0x5:
            self.rgData.append(file.read(4))
        elif t == 0x6:
            self.rgData.append(file.read(8))
        elif t == 0x7:
            self.rgData.append(fn.PrtFourBytesOfLengthFollowedByData(file, self))
        elif t in (0x8, 0x9, 0xA, 0xB, 0xC, 0xD):
            count = 1
            if t in (0x9, 0xB, 0xD):
                (count,) = struct.unpack("<I", file.read(4))
            stream = {0x8: OIDs, 0x9: OIDs, 0xA: OSIDs, 0xB: OSIDs}.get(t, ContextIDs)
            self.rgData.append(fn.PropertySet.get_compact_ids(stream, count))
        elif t == 0x10:
            # prtArrayOfPropertyValues: count, then (if count) a PropertyID and that many property sets
            (count,) = struct.unpack("<I", file.read(4))
            items = []
            if count:
                fn.PropertyID(file)
                items = [fn.PropertySet(file, OIDs, OSIDs, ContextIDs, document) for _ in range(count)]
            self.rgData.append(_Opaque(items))
        elif t == 0x11:
            self.rgData.append(_Opaque(fn.PropertySet(file, OIDs, OSIDs, ContextIDs, document)))
        else:
            raise ValueError("rgPrids[i].type is not valid")


class _Opaque:
    """Nested property data we don't format; str() keeps get_properties() from crashing."""

    def __init__(self, value):
        self.value = value

    def __len__(self):
        return 0

    def __str__(self):
        return "<nested>"


def apply() -> None:
    global _applied
    if _applied:
        return
    fn.ObjectSpaceObjectStreamOfIDs.read = _read
    fn.PropertySet.__init__ = _property_set_init
    _applied = True
