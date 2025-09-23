"""CSV logging utility for the Thermal Protocol Logger component."""

from __future__ import annotations

import csv
import os
from typing import Iterable, List

from .const import STORAGE_DIR_NAME


class ThermalProtocolCsvLogger:
	"""Simple wrapper around Python's CSV writer to log thermal protocol data."""

	def __init__(self, file_path: str) -> None:
		# Ensure directory exists
		directory = os.path.dirname(file_path)
		if directory and not os.path.exists(directory):
			os.makedirs(directory, exist_ok=True)
		self.file_path = file_path
		self._file = None  # type: ignore[assignment]
		self._writer = None

	def initialize(self) -> None:
		"""Open the CSV file and write the header row."""
		# Open file in append mode but create if not exists
		self._file = open(self.file_path, "w", newline="", encoding="utf-8")
		self._writer = csv.writer(self._file)
		# Write header
		header = [
			"timestamp",
			"mode",
			"room",
			"temp_in",
			"temp_out",
			"delta_t",
			"humidity",
			"heating",
			"window_open",
			"solar",
		]
		self._writer.writerow(header)

	def write_rows(self, rows: Iterable[List]) -> None:
		"""Write multiple rows to the CSV file."""
		if not self._file or not self._writer:
			raise RuntimeError("CSV logger not initialized")
		self._writer.writerows(rows)
		self._file.flush()

	def close(self) -> None:
		"""Close the underlying file handle."""
		if self._file:
			try:
				self._file.close()
			finally:
				self._file = None
				self._writer = None