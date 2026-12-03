from hashlib import sha256

from smpclient.mcuboot import (
    IMAGE_HEADER_SIZE,
    IMAGE_HEADER_STRUCT,
    IMAGE_TLV,
    IMAGE_TLV_INFO_MAGIC,
    IMAGE_TLV_INFO_STRUCT,
    IMAGE_TLV_STRUCT,
    ImageHeader,
    ImageInfo,
    ImageTLVInfo,
    ImageVersion,
)


def with_version(unsigned_image: bytes, version: ImageVersion) -> bytes:
    header = ImageHeader.loads(unsigned_image[:IMAGE_HEADER_SIZE])
    tlv_area = header.hdr_size + header.img_size + header.protect_tlv_size
    tlv_info = ImageTLVInfo.loads(
        unsigned_image[tlv_area : tlv_area + IMAGE_TLV_INFO_STRUCT.size], IMAGE_TLV_INFO_MAGIC
    )
    if (
        tlv_types := [
            tlv.header.type
            for tlv in ImageInfo.parse_tlvs(
                unsigned_image[tlv_area + IMAGE_TLV_INFO_STRUCT.size : tlv_area + tlv_info.tlv_tot]
            )
        ]
    ) != [IMAGE_TLV.SHA256]:
        raise ValueError(f"only an image whose sole TLV is SHA256 can be re-versioned: {tlv_types}")

    hashed = (
        IMAGE_HEADER_STRUCT.pack(
            header.magic,
            header.load_addr,
            header.hdr_size,
            header.protect_tlv_size,
            header.img_size,
            header.flags,
            version.major,
            version.minor,
            version.revision,
            version.build_num,
        )
        + unsigned_image[IMAGE_HEADER_SIZE:tlv_area]
    )
    digest = sha256(hashed).digest()
    return (
        hashed
        + IMAGE_TLV_INFO_STRUCT.pack(IMAGE_TLV_INFO_MAGIC, tlv_info.tlv_tot)
        + IMAGE_TLV_STRUCT.pack(IMAGE_TLV.SHA256, len(digest))
        + digest
        + unsigned_image[tlv_area + tlv_info.tlv_tot :]
    )
