import asyncio
from bleak import BleakClient


DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"


async def set_brightness(client, brightness):

    if brightness < 0 or brightness > 100:
        raise ValueError("Brightness must be 0-100")

    command = bytes([
        0x7E,
        0x04,
        0x01,
        brightness,
        0x01,
        0xFF,
        0xFF,
        0x00,
        0xEF
    ])

    print(
        f"Brightness {brightness}% -> "
        f"{command.hex(' ')}"
    )

    await client.write_gatt_char(
        WRITE_UUID,
        command,
        response=False
    )


async def main():

    async with BleakClient(DEVICE_ADDRESS) as client:

        print("Connected:", client.is_connected)

        print("100%")
        await set_brightness(client, 100)
        await asyncio.sleep(2)

        print("50%")
        await set_brightness(client, 50)
        await asyncio.sleep(2)

        print("20%")
        await set_brightness(client, 20)
        await asyncio.sleep(2)

        print("100%")
        await set_brightness(client, 100)


asyncio.run(main())
