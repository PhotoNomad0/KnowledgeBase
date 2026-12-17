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


def _list_sizes(file, document) -> dict[int, int]:
    """FileNodeListID -> number of FileNodes, from the transaction log ([MS-ONESTORE] 2.3.3).

    Only the first cTransactionsInLog transactions are committed; later entries are ignored.
    """
    sizes = getattr(document, "_kb_list_sizes", None)
    if sizes is not None:
        return sizes
    sizes = {}
    header = document.header
    fcr, remaining = header.fcrTransactionLog, header.cTransactionsInLog
    pos = file.tell()
    try:
        pending: dict[int, int] = {}
        while remaining > 0 and not fcr.isFcrNil() and fcr.cb >= 12:
            file.seek(fcr.stp)
            for _ in range((fcr.cb - 12) // 8):
                src, switch = struct.unpack("<II", file.read(8))
                if src == 1:  # sentinel: end of one transaction
                    sizes.update(pending)
                    pending = {}
                    remaining -= 1
                    if remaining == 0:
                        break
                elif src:
                    pending[src] = switch
            if remaining == 0:
                break
            file.seek(fcr.stp + fcr.cb - 12)
            fcr = fn.FileChunkReference64x32(file.read(12))
    finally:
        file.seek(pos)
    document._kb_list_sizes = sizes
    return sizes


def _fragment_init(self, file, document, end):
    """FileNodeListFragment that stops at the node count from the transaction log.

    Upstream reads until the fragment runs out, so stale bytes left after a list's last node
    are parsed as garbage nodes ("'FileNode' object has no attribute 'data'").
    """
    limit_of = _list_sizes(file, document)
    self.fileNodes = []
    self.fileNodeListHeader = fn.FileNodeListHeader(file)
    list_id = self.fileNodeListHeader.FileNodeListID
    counts = document.__dict__.setdefault("_kb_nodes_read", {})
    if self.fileNodeListHeader.nFragmentSequence == 0:
        counts[list_id] = 0
    limit = limit_of.get(list_id)
    while file.tell() + 24 < end:
        if limit is not None and counts.get(list_id, 0) >= limit:
            break
        node = fn.FileNode(file, document)
        node_id = node.file_node_header.file_node_id
        if node_id in (0, 0xFF):  # padding / ChunkTerminatorFND
            break
        self.fileNodes.append(node)
        counts[list_id] = counts.get(list_id, 0) + 1
    file.seek(end - 20)
    self.nextFragment = fn.FileChunkReference64x32(file.read(12))
    (self.footer,) = struct.unpack("<Q", file.read(8))


def apply() -> None:
    global _applied
    if _applied:
        return
    fn.ObjectSpaceObjectStreamOfIDs.read = _read
    fn.PropertySet.__init__ = _property_set_init
    fn.FileNodeListFragment.__init__ = _fragment_init
    _applied = True
