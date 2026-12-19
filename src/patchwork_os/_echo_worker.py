# SPDX-License-Identifier: Apache-2.0
"""Literal byte echo. No interpreter, command parsing or line buffering."""
import os


def main() -> None:
    while data := os.read(0, 4096):
        while data:
            data = data[os.write(1, data):]


if __name__ == "__main__":
    main()
