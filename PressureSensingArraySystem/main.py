from machine import Pin, SPI
import time
import socket
import network

# ------------------------------------------------------------
# CONFIGURATION
# ------------------------------------------------------------

SERVER_PORT = 9932
UPDATE_INTERVAL = 0.05  # 20Hz

# ------------------------------------------------------------
# SPI SETUP (shared by all ADS1256 modules)
# ------------------------------------------------------------

spi = SPI(
    0,
    baudrate=1_000_000,
    polarity=0,
    phase=1,
    bits=8,
    firstbit=SPI.MSB,
    sck=Pin(18),
    mosi=Pin(19),
    miso=Pin(16)
)

# ------------------------------------------------------------
# CHIP SELECT PINS
# ------------------------------------------------------------

CS_PINS = [
    Pin(17, Pin.OUT, value=1),   # ADC0
    Pin(14, Pin.OUT, value=1),   # ADC1
    Pin(13, Pin.OUT, value=1),   # ADC2
    Pin(12, Pin.OUT, value=1)    # ADC3
]

# ------------------------------------------------------------
# DRDY PINS
# ------------------------------------------------------------

DRDY_PINS = [
    Pin(20, Pin.IN),  # ADC0
    Pin(21, Pin.IN),  # ADC1
    Pin(22, Pin.IN),  # ADC2
    Pin(26, Pin.IN)   # ADC3
]

# ------------------------------------------------------------
# ADS1256 COMMANDS
# ------------------------------------------------------------

CMD_WREG   = 0x50
CMD_RREG   = 0x10
CMD_SYNC   = 0xFC
CMD_WAKEUP = 0x00
CMD_RDATA  = 0x01

# ------------------------------------------------------------
# CLIENT LIST
# ------------------------------------------------------------

clients = []

# ------------------------------------------------------------
# SOCKET HELPERS
# ------------------------------------------------------------

def cleanup_client(client):
    try:
        client.close()
    except:
        pass

    if client in clients:
        clients.remove(client)

def broadcast(message):

    dead_clients = []

    for client in clients:
        try:
            client.sendall(message)
        except:
            dead_clients.append(client)

    for client in dead_clients:
        cleanup_client(client)

def accept_new_clients(server_socket):

    while True:

        try:
            client, addr = server_socket.accept()

            client.setblocking(False)

            clients.append(client)

            print("TCP Client Connected:", addr)

        except OSError:
            break

        except Exception:
            break

# ------------------------------------------------------------
# SPI HELPERS
# ------------------------------------------------------------

def cs_low(i):
    CS_PINS[i].value(0)

def cs_high(i):
    CS_PINS[i].value(1)

def write_cmd(i, cmd):
    cs_low(i)
    spi.write(bytearray([cmd]))
    cs_high(i)

def write_reg(i, reg, value):
    cs_low(i)
    spi.write(bytearray([CMD_WREG | reg, 0x00, value]))
    cs_high(i)

def wait_drdy(i, timeout_ms=100):

    start = time.ticks_ms()

    while DRDY_PINS[i].value() == 1:

        if time.ticks_diff(time.ticks_ms(), start) >= timeout_ms:
            return False

    return True

def read_data(i):

    cs_low(i)

    spi.write(bytearray([CMD_RDATA]))

    time.sleep_us(10)

    raw = spi.read(3)

    cs_high(i)

    if raw is None or len(raw) != 3:
        raise RuntimeError("SPI read failed")

    value = (raw[0] << 16) | (raw[1] << 8) | raw[2]

    if value & 0x800000:
        value -= 0x1000000

    return value

# ------------------------------------------------------------
# ADS1256 INITIALIZATION
# ------------------------------------------------------------

def init_ads1256(i):

    try:

        write_reg(i, 0x00, 0x01)  # STATUS
        write_reg(i, 0x01, 0x00)  # MUX
        write_reg(i, 0x02, 0x01)  # GAIN = 1
        write_reg(i, 0x03, 0xF0)  # 1000 SPS

        write_cmd(i, CMD_SYNC)
        write_cmd(i, CMD_WAKEUP)

        return wait_drdy(i)

    except Exception:
        return False

# ------------------------------------------------------------
# CHANNEL SELECT
# ------------------------------------------------------------

def set_channel(i, ch):

    mux = (ch << 4) | 0x08

    write_reg(i, 0x01, mux)

    write_cmd(i, CMD_SYNC)
    write_cmd(i, CMD_WAKEUP)

# ------------------------------------------------------------
# READ ALL CHANNELS OF ONE ADC
# ------------------------------------------------------------

def read_all_channels(i):

    readings = []

    for ch in range(8):

        try:

            set_channel(i, ch)

            if not wait_drdy(i):
                readings.append(0)
                continue

            value = read_data(i)

            readings.append(value)

        except Exception:

            readings.append(0)

    return readings

# ------------------------------------------------------------
# WIFI SETUP
# ------------------------------------------------------------

print("Initializing WiFi...")

SSID = "SSID"
PASSWORD = "PASS"

wlan = network.WLAN(network.STA_IF)
wlan.active(True)

if not wlan.isconnected():

    print("Connecting to WiFi...")

    wlan.connect(
        SSID,
        PASSWORD
    )

    while not wlan.isconnected():
        time.sleep(0.5)

print("Connected to:", SSID)

try:
    ip = wlan.ifconfig()[0]
    print("IP Address:", ip)
except:
    print("IP Address: Unknown")

# ------------------------------------------------------------
# TCP SERVER
# ------------------------------------------------------------

print("Starting TCP Server...")

server_socket = socket.socket()

try:
    server_socket.setsockopt(socket.SOL_SOCKET,
                             socket.SO_REUSEADDR,
                             1)
except:
    pass

server_socket.bind(('', SERVER_PORT))
server_socket.listen(8)
server_socket.setblocking(False)

print("TCP Listening on Port", SERVER_PORT)

# ------------------------------------------------------------
# INITIALIZE ADCS
# ------------------------------------------------------------

adc_active = []

print("Initializing ADS1256 modules...")

for adc in range(4):

    online = init_ads1256(adc)

    adc_active.append(online)

    if online:
        print("ADC{} ONLINE".format(adc))
    else:
        print("ADC{} OFFLINE".format(adc))

print("Starting acquisition...")

# ------------------------------------------------------------
# MAIN LOOP
# ------------------------------------------------------------

while True:

    try:

        # Accept any newly connected clients
        accept_new_clients(server_socket)

        all_readings = []

        for adc in range(4):

            if adc_active[adc]:
                values = read_all_channels(adc)
            else:
                values = [0] * 8

            all_readings.extend(values)

        # Remove ADC3 CH6 and CH7
        all_readings = all_readings[:30]

        if len(all_readings) != 30:
            all_readings = [0] * 30

        # EXACT SAME FORMAT AS SERIAL CLIENT EXPECTS
        packet = "Results: {}\n".format(all_readings)

        # USB CDC output
        print(packet.rstrip())

        # Network output
        broadcast(packet.encode())

    except Exception as e:

        error_packet = "Results: {}\n".format([0] * 30)

        print("MAIN LOOP ERROR:", e)

        try:
            broadcast(error_packet.encode())
        except:
            pass

    time.sleep(UPDATE_INTERVAL)