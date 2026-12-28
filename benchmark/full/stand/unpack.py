import gzip
from pathlib import Path


def unpack_disk(source, target):
    """Write the virtual disk as a sparse file and publish only a complete image."""
    block_size = 1024 * 1024
    empty = bytes(block_size)
    staging = target.with_suffix(".partial")
    with gzip.open(source, "rb") as stream, staging.open("wb") as disk:
        while chunk := stream.read(block_size):
            if chunk == empty:
                disk.seek(block_size, 1)
            else:
                disk.write(chunk)
        if disk.tell() != 8 * 1024**3:
            raise ValueError(f"Unexpected disk size {disk.tell()}")
        disk.truncate()
    staging.replace(target)


if __name__ == "__main__":
    unpack_disk(Path("rootfs.ext4.gz"), Path("rootfs.ext4"))
