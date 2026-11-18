"""Streaming, strict CSV reading. Cell text is returned exactly as written.

Memory use is bounded by one row: the file is decoded incrementally and read
line by line. Decoding is strict; the first undecodable byte fails the file
with its byte offset. Only ``\\n``, ``\\r\\n`` and ``\\r`` end lines.
"""

from __future__ import annotations

import codecs
import csv
import io
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import BinaryIO

from memreda.ingestion.domain.issues import FileLevelError, IssueCode
from memreda.ingestion.domain.profile import FileFormat

OpenStream = Callable[[], AbstractContextManager[BinaryIO]]


@dataclass(frozen=True, slots=True)
class Limits:
    """Synchronous-ingestion limits. The defaults come from measurements (ADR 0004) and
    must match the defaults of the ``ingest_*`` settings in ``core.config``."""

    max_file_bytes: int = 10_485_760
    max_rows: int = 10_000
    max_columns: int = 200
    max_cell_chars: int = 4_096
    max_blank_lines: int = 10_000


@dataclass(frozen=True, slots=True)
class RawRecord:
    line_number: int  # 1-based physical line where the record starts
    cells: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BlankLine:
    line_number: int


@dataclass(frozen=True, slots=True)
class CsvHeader:
    names: tuple[str, ...]  # trimmed
    line_number: int

    def index_of(self, name: str, *, case_insensitive: bool) -> list[int]:
        key = name.strip()
        if case_insensitive:
            key = key.casefold()
            return [i for i, n in enumerate(self.names) if n.casefold() == key]
        return [i for i, n in enumerate(self.names) if n == key]


def find_decode_error_offset(open_stream: OpenStream, encoding: str) -> int:
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    consumed = 0
    with open_stream() as stream:
        while chunk := stream.read(65_536):
            try:
                decoder.decode(chunk)
            except UnicodeDecodeError as exc:
                return consumed + exc.start
            consumed += len(chunk)
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError as exc:
            return consumed + exc.start
    return consumed


@contextmanager
def _text(open_stream: OpenStream, fmt: FileFormat) -> Iterator[io.TextIOWrapper]:
    with open_stream() as raw:
        text = io.TextIOWrapper(raw, encoding=fmt.encoding, errors="strict", newline="")
        try:
            yield text
        finally:
            text.detach()


def read_csv(
    open_stream: OpenStream, fmt: FileFormat, limits: Limits
) -> Generator[CsvHeader | RawRecord | BlankLine, None, None]:
    """Yield the header first, then data records and blank lines in file order.

    Raises ``FileLevelError`` for anything that makes the file unusable.
    """
    try:
        yield from _read(open_stream, fmt, limits)
    except UnicodeDecodeError:
        offset = find_decode_error_offset(open_stream, fmt.encoding)
        raise FileLevelError(
            IssueCode.ENCODING_ERROR,
            f"File is not valid {fmt.encoding} at byte offset {offset}",
            byte_offset=offset,
        ) from None


def _read(
    open_stream: OpenStream, fmt: FileFormat, limits: Limits
) -> Iterator[CsvHeader | RawRecord | BlankLine]:
    with _text(open_stream, fmt) as text:
        reader = csv.reader(text, delimiter=fmt.delimiter, quotechar=fmt.quotechar, strict=True)
        header: CsvHeader | None = None
        data_rows = 0
        blank_lines = 0
        previous_line = 0
        while True:
            try:
                cells = next(reader)
            except StopIteration:
                break
            except csv.Error as exc:
                raise FileLevelError(
                    IssueCode.MALFORMED_CSV,
                    f"Malformed CSV near line {reader.line_num}: {exc}",
                    line_number=reader.line_num,
                ) from None
            start_line = previous_line + 1
            previous_line = reader.line_num
            if any("\x00" in c for c in cells):
                # PostgreSQL text cannot hold NUL; such a file is binary or corrupt.
                raise FileLevelError(
                    IssueCode.MALFORMED_CSV,
                    f"NUL character on line {start_line}",
                    line_number=start_line,
                )
            if len(cells) > limits.max_columns:
                raise FileLevelError(
                    IssueCode.TOO_MANY_COLUMNS,
                    f"Line {start_line} has more than {limits.max_columns} columns",
                    line_number=start_line,
                    limit=limits.max_columns,
                )
            if header is None:
                if start_line < fmt.header_row:
                    continue
                if not cells or all(not c.strip() for c in cells):
                    raise FileLevelError(
                        IssueCode.HEADER_MISSING,
                        f"No header found on line {start_line}",
                        line_number=start_line,
                    )
                header = CsvHeader(tuple(c.strip() for c in cells), start_line)
                yield header
                continue
            if not cells or all(c == "" for c in cells):
                blank_lines += 1
                if blank_lines > limits.max_blank_lines:
                    raise FileLevelError(
                        IssueCode.TOO_MANY_BLANK_LINES,
                        f"More than {limits.max_blank_lines} empty lines",
                        line_number=start_line,
                        limit=limits.max_blank_lines,
                    )
                yield BlankLine(start_line)
                continue
            data_rows += 1
            if data_rows > limits.max_rows:
                raise FileLevelError(
                    IssueCode.TOO_MANY_ROWS,
                    f"More than {limits.max_rows} data rows",
                    limit=limits.max_rows,
                )
            yield RawRecord(start_line, tuple(cells))
        if header is None:
            raise FileLevelError(IssueCode.HEADER_MISSING, "File has no header row")
        if data_rows == 0:
            raise FileLevelError(IssueCode.NO_DATA_ROWS, "File has no data rows after the header")


def read_header(open_stream: OpenStream, fmt: FileFormat, limits: Limits) -> CsvHeader | None:
    """The header row, reading only as far as it. ``None`` if the file has no usable header."""
    records = read_csv(open_stream, fmt, limits)
    try:
        for item in records:
            if isinstance(item, CsvHeader):
                return item
    except FileLevelError:
        return None
    finally:
        records.close()
    return None
