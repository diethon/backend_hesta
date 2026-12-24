import asyncio
import json
import threading

import paho.mqtt.client as mqtt

from ble_led import BleLedController


# =================================================
# CONFIG
# =================================================

MQTT_BROKER = "192.168.88.104"
MQTT_PORT = 1883

MQTT_TOPIC = "hesta/device/led-strip-01/command"

BLE_ADDRESS = "BE:59:E6:00:0F:73"


# =================================================
# GLOBAL EVENT LOOP
# =================================================

loop = asyncio.new_event_loop()


def run_loop():

    asyncio.set_event_loop(loop)

    loop.run_forever()


threading.Thread(
    target=run_loop,
    daemon=True
).start()


# =================================================
# BLE
# =================================================

led = BleLedController(BLE_ADDRESS)


async def connect_ble_with_retry():

    while True:

        try:

            await led.connect()

            print("[BLE] Ready")

            return

        except Exception as e:

            print(
                "[BLE] Connection failed:",
                e
            )

            print(
                "[BLE] Retrying in 5 seconds..."
            )

            await asyncio.sleep(5)


asyncio.run_coroutine_threadsafe(
    connect_ble_with_retry(),
    loop
).result()


# =================================================
# MQTT CALLBACK
# =================================================

def on_connect(client, userdata, flags, rc, properties=None):

    if rc == 0:

        print("[MQTT] Connected")

        client.subscribe(
            MQTT_TOPIC
        )

        print(
            f"[MQTT] Subscribed: "
            f"{MQTT_TOPIC}"
        )

    else:

        print(
            f"[MQTT] Connection failed: {rc}"
        )


def on_message(client, userdata, msg):

    print("\n[MQTT] MESSAGE")

    print("Topic:", msg.topic)

    print("RAW:", msg.payload)

    print(
        "TEXT:",
        msg.payload.decode("utf-8", errors="replace")
    )

    try:

        payload = json.loads(
            msg.payload.decode("utf-8")
        )

        

        print("Payload:", payload)

        action = payload.get("action")

        # ==========================================
        # POWER ON
        # ==========================================

        if action == "POWER_ON":

            asyncio.run_coroutine_threadsafe(
                led.power_on(),
                loop
            )

        # ==========================================
        # POWER OFF
        # ==========================================

        elif action == "POWER_OFF":

            asyncio.run_coroutine_threadsafe(
                led.power_off(),
                loop
            )

        # ==========================================
        # RGB
        # ==========================================

        elif action == "SET_RGB":

            r = payload.get("r", 255)
            g = payload.get("g", 255)
            b = payload.get("b", 255)

            asyncio.run_coroutine_threadsafe(
                led.set_rgb(r, g, b),
                loop
            )

        # ==========================================
        # BRIGHTNESS
        # ==========================================

        elif action == "SET_BRIGHTNESS":

            brightness = payload.get(
                "brightness",
                100
            )

            asyncio.run_coroutine_threadsafe(
                led.set_brightness(
                    brightness
                ),
                loop
            )

        else:

            print(
                "[MQTT] Unknown action:",
                action
            )

    except Exception as e:

        print(
            "[MQTT] Error:",
            e
        )


# =================================================
# MQTT
# =================================================

client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2
)

client.on_connect = on_connect
client.on_message = on_message


print(
    f"[MQTT] Connecting to "
    f"{MQTT_BROKER}:{MQTT_PORT}"
)

client.connect(
    MQTT_BROKER,
    MQTT_PORT,
    60
)


print("[GATEWAY] Running...")

client.loop_forever()
