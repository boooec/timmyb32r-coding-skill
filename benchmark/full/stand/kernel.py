from pathlib import Path
import struct
import tarfile
import zlib


def extract_kernel(source):
    """Unwrap Alpine's compressed ARM64 kernel for the VZ Linux boot loader."""
    if source[4:8] != b"zimg" or source[24:28] != b"gzip":
        raise ValueError("Expected the gzip-compressed Alpine arm64 kernel")
    offset, size = struct.unpack_from("<II", source, 8)
    stream = zlib.decompressobj(31)
    image = stream.decompress(source[offset:offset + size])
    if not stream.eof or image[56:60] != b"ARM\x64":
        raise ValueError("Invalid arm64 Image")
    if stream.unused_data not in (b"", len(image).to_bytes(4, "little")):
        raise ValueError("Unexpected kernel trailer")
    return image


def main():
    with tarfile.open("base.tar") as source:
        image = extract_kernel(source.extractfile("boot/vmlinuz-virt").read())
        initrd = source.extractfile("boot/initramfs-virt").read()
    Path("Image").write_bytes(image)
    Path("initrd").write_bytes(initrd)


if __name__ == "__main__":
    main()
