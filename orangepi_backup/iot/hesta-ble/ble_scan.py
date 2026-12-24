import asyncio
from bleak import BleakScanner


async def main():
    print("=== BLE SCANNER ===")
    print("Scanning for 10 seconds...\n")

    devices = await BleakScanner.discover(timeout=10)

    for device in devices:
        print(f"Name: {device.name}")
        print(f"Address: {device.address}")
        print("-" * 40)


asyncio.run(main())

