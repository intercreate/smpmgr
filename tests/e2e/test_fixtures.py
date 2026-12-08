from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from smpclient.mcuboot import (
    IMAGE_HEADER_SIZE,
    IMAGE_TLV,
    IMAGE_TLV_INFO_MAGIC,
    IMAGE_TLV_INFO_STRUCT,
    IMAGE_TLV_STRUCT,
    ImageHeader,
    ImageInfo,
    ImageTLVInfo,
    ImageVersion,
)

from tests.e2e.images import with_version
from tests.e2e.qemu import (
    DIRECT_XIP_WITH_REVERT,
    FIXTURES,
    RAM_LOAD,
    RAM_LOAD_WITH_REVERT,
    RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
    SWAP,
    SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
    SWAP_2_IMAGES_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
    SWAP_WITH_SERIAL_RECOVERY,
    SWAP_WITH_SERIAL_RECOVERY_NO_IMAGE_STATE_ZEPHYR_4_5_0,
    SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
    Firmware,
)


@pytest.mark.parametrize(
    "digest, name",
    (line.split(maxsplit=1) for line in (FIXTURES / "SHA256SUMS").read_text().splitlines()),
)
def test_vendored_fixture_matches_sha256sums(digest: str, name: str) -> None:
    assert sha256((FIXTURES / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    "firmware",
    (
        SWAP,
        RAM_LOAD,
        RAM_LOAD_WITH_REVERT,
        RAM_LOAD_WITH_REVERT_DIRECT_UPLOAD,
        DIRECT_XIP_WITH_REVERT,
        SWAP_WITH_SERIAL_RECOVERY,
        SWAP_2_IMAGES_WITH_SERIAL_RECOVERY,
        SWAP_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
        SWAP_2_IMAGES_WITH_SERIAL_RECOVERY_ZEPHYR_4_5_0,
        SWAP_WITH_SERIAL_RECOVERY_NO_IMAGE_STATE_ZEPHYR_4_5_0,
    ),
    ids=(
        "swap",
        "ram_load",
        "ram_load_with_revert",
        "ram_load_with_revert_direct_upload",
        "direct_xip_with_revert",
        "swap_with_serial_recovery",
        "swap_2_images_with_serial_recovery",
        "swap_with_serial_recovery-zephyr_4.5.0",
        "swap_2_images_with_serial_recovery-zephyr_4.5.0",
        "swap_with_serial_recovery_no_image_state-zephyr_4.5.0",
    ),
)
def test_with_version_rehashes_an_unsigned_image(firmware: Firmware, tmp_path: Path) -> None:
    original = ImageInfo.load_file(str(firmware.signed_image))
    upgrade = tmp_path / "upgrade.signed.bin"
    upgrade.write_bytes(with_version(firmware.signed_image.read_bytes(), ImageVersion(1, 2, 3, 4)))

    reversioned = ImageInfo.load_file(str(upgrade))

    assert reversioned.header == replace(original.header, ver=ImageVersion(1, 2, 3, 4))
    assert (
        reversioned.get_tlv(IMAGE_TLV.SHA256).value
        == sha256(
            upgrade.read_bytes()[
                : sum(
                    (
                        reversioned.header.hdr_size,
                        reversioned.header.img_size,
                        reversioned.header.protect_tlv_size,
                    )
                )
            ]
        ).digest()
        != original.get_tlv(IMAGE_TLV.SHA256).value
    )


def with_ed25519_tlv(unsigned_image: bytes) -> bytes:
    header = ImageHeader.loads(unsigned_image[:IMAGE_HEADER_SIZE])
    tlv_area = header.hdr_size + header.img_size + header.protect_tlv_size
    tlv_info = ImageTLVInfo.loads(
        unsigned_image[tlv_area : tlv_area + IMAGE_TLV_INFO_STRUCT.size], IMAGE_TLV_INFO_MAGIC
    )
    signature = IMAGE_TLV_STRUCT.pack(IMAGE_TLV.ED25519, 64) + bytes(64)
    return (
        unsigned_image[:tlv_area]
        + IMAGE_TLV_INFO_STRUCT.pack(IMAGE_TLV_INFO_MAGIC, tlv_info.tlv_tot + len(signature))
        + unsigned_image[tlv_area + IMAGE_TLV_INFO_STRUCT.size : tlv_area + tlv_info.tlv_tot]
        + signature
        + unsigned_image[tlv_area + tlv_info.tlv_tot :]
    )


def test_with_version_refuses_a_signed_image() -> None:
    with pytest.raises(ValueError, match="sole TLV is SHA256"):
        with_version(with_ed25519_tlv(SWAP.signed_image.read_bytes()), ImageVersion(1, 0, 0, 0))
