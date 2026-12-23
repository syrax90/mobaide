# Wire-protocol versions

The Mobaide system uses a single **integer** ``protocol_version`` as the authoritative compatibility signal between the Android app, ``mobaide_agent``, and ``central_server``. The three human-facing semvers (``android-vX.Y.Z``, ``agent-vX.Y.Z``, ``server-vX.Y.Z``) are independent and ship on their own cadence; they do **not** gate compatibility.

**Naming note.** The product calls a named launch folder a **workspace**. The wire and storage names still say "project" for compatibility: the ``/api/projects…`` routes, ``projects.changed``, JSON keys such as ``project_name``, and the agent file ``projects.json``.

On this page:

* [proto-v8 (current)](#proto-v8-current)
* [proto-v7 (superseded by proto-v8)](#proto-v7-superseded-by-proto-v8)
* [proto-v6 (superseded by proto-v7)](#proto-v6-superseded-by-proto-v7)
* [proto-v5 (superseded by proto-v6)](#proto-v5-superseded-by-proto-v6)
* [proto-v4 (superseded by proto-v5)](#proto-v4-superseded-by-proto-v5)
* [proto-v3 (superseded by proto-v4)](#proto-v3-superseded-by-proto-v4)
* [proto-v2 (superseded by proto-v3)](#proto-v2-superseded-by-proto-v3)
* [Application-level WebSocket close codes](#application-level-websocket-close-codes)
* [proto-v1 (superseded by proto-v2)](#proto-v1-superseded-by-proto-v2)
* [How to bump](#how-to-bump)

## proto-v8 (current)

* Specified: 2026-11-30. In use from 2026-12-01, in compatible mode: a device that is enrolled with an agent uses the secure channel for all traffic to that agent, and every other pair of device and agent works as in proto-v7.
* The constants are in [Secure channel version constants](#secure-channel-version-constants).
* Everything in proto-v7 stays valid. proto-v8 adds the secure channel and changes no plaintext message.
* 2026-12-08, no version change: device management with orders from an enrolled device, the browser setting, and device approval (see [Secure channel device management](#secure-channel-device-management)). An older agent answers the new paths with ``404``.
* 2026-12-09, no version change: [strict mode](#secure-channel-strict-mode) as a setting, [alerts](#secure-channel-alerts) whose content stays inside the secure channel in strict mode, and [custom agent types that the agent keeps](#custom-agent-types-on-the-agent).
* This chapter is the contract for the end-to-end **secure channel** between one device and one agent. The relay moves the bytes of a secure channel. It cannot read them and cannot change them.

The agent (Python), Android, iOS and web each have their own implementation of this chapter. All four must pass the shared test vectors (see [Secure channel test vectors](#secure-channel-test-vectors)).

### Secure channel terms

| Term | Meaning |
|------|---------|
| Device | One install of a client: an Android app, an iOS app, or one browser profile. |
| Agent key | The long-term X25519 key pair of one agent. The private part never leaves the computer. |
| Device key | The long-term X25519 key pair of one device, one per signed-in account. The private part never leaves the device. |
| Pinned agent key | The agent public key that a device stored at pairing. The device talks only to this key. |
| Enrolled device | A device whose public key is on the agent's device list. |
| Connection | One WebSocket between a device and the relay, for one purpose. Each connection has its own secure channel and its own keys. |
| Message | One application frame, as the connection carries it today (a binary session frame or a JSON text frame). |
| Record | One encrypted unit on the wire. A message travels in one or more records. |

Keys and secrets are raw 32-byte values. Inside JSON they are lowercase hex strings of 64 characters.

### Secure channel connection order

Every connection runs the same five steps. The device starts.

```text
device                                   agent
  | -- handshake message 1 (device hello) --> |
  | <-- handshake message 2 ----------------- |
  | -- record: open request ----------------> |
  | <-- record: open result ----------------- |
  | <== records: messages, both ways ======> |
```

* One WebSocket **binary** message carries exactly one handshake message or exactly one record. Do not use base64.
* A WebSocket **text** message on a secure connection is never agent data. Only the relay can send one (for example a close reason). A device shows it to nobody and takes no parameter from it.
* A reconnect is a new connection. It runs a new handshake and gets new keys. There is no key change inside a connection.
* Each handshake message must arrive within 10 seconds of the step before. If it does not, the waiting side closes with ``4020``.
* The open request must arrive within 10 seconds of handshake message 2, and the open result within 10 seconds of the open request. If one does not, the waiting side closes with ``4027``.
* The agent lets at most 64 connections wait for an open request at one time. It closes a new connection over that limit with ``4024``.

### Secure channel handshake

The handshake is ``Noise_IK_25519_AESGCM_SHA256`` from the Noise Protocol Framework specification, revision 34 (https://noiseprotocol.org/noise.html). The device is the initiator. The agent is the responder.

```text
<- s
...
-> e, es, s, ss
<- e, ee, se
```

| Part | Choice |
|------|--------|
| Key agreement | X25519 (RFC 7748). An all-zero result fails the handshake. |
| Cipher | AES-256-GCM. The nonce is 4 zero bytes, then the 64-bit Noise counter in big-endian order. The tag has 16 bytes. |
| Hash | SHA-256. Key derivation is the Noise HKDF with HMAC-SHA-256. |
| Pre-message | The device knows the agent public key before the handshake. It takes that key from its pinned store, never from the relay. |

| Message | Direction | Bytes |
|---------|-----------|-------|
| 1 | device → agent | ``e`` (32) + encrypted device public key (32 + 16) + encrypted [device hello](#secure-channel-device-hello) (length + 16). At least 96 bytes. |
| 2 | agent → device | ``e`` (32) + encrypted empty payload (16). Exactly 48 bytes. |

Rules:

* Message 2 carries no payload in channel version 1. A device closes when it finds one.
* After message 2, both sides split the Noise state into two cipher keys: one for device → agent records and one for agent → device records.
* Message 1 alone proves nothing, because the relay can send an old message 1 again. The agent answers it, but it runs nothing, sends nothing more, and changes no state until the [open request](#secure-channel-first-records) of the same connection is valid.
* The agent learns the device public key from message 1. The relay never sees it.
* Write only the handshake logic. X25519, AES-GCM, SHA-256 and HMAC come from the platform library or an audited library.

### Secure channel prologue

Both sides build the prologue from values that they know themselves. The handshake fails when the two prologues differ. So the relay cannot move a connection to a different agent, purpose or session, and cannot force an older channel version.

| Field | Bytes | Value |
|-------|-------|-------|
| Label | 20 | ASCII ``MobaideSecureChannel`` |
| Channel version | 1 | ``0x01`` |
| Purpose | 1 | See the table below |
| Agent ID length | 1 | 1 to 255 |
| Agent ID | 1–255 | UTF-8 |
| Session ID length | 1 | 0 to 255 |
| Session ID | 0–255 | UTF-8. Present only for the purpose ``session_io``. |

| Purpose | Value | Carries | Message type |
|---------|-------|---------|--------------|
| ``session_io`` | ``0x01`` | The I/O of one session (terminal and chat frames) | Binary |
| ``sessions_list`` | ``0x02`` | The session list stream | JSON text |
| ``events`` | ``0x03`` | The agent events stream | JSON text |
| ``autoscan`` | ``0x04`` | One Auto Scan stream | JSON text |
| ``requests`` | ``0x05`` | The [request channel](#secure-channel-request-channel) | JSON text |

The first four values equal the tunnel channel types of ``relay/envelope.py``. JSON text is UTF-8.

The agent takes the purpose and the session ID of a connection from the relay only as a hint for the prologue. A false hint makes the handshake fail.

### Secure channel device hello

The payload of handshake message 1 is one JSON object. It carries no command and no secret.

| Field | Type | Rule |
|-------|------|------|
| ``name`` | string | The device name for the device list. 1 to 100 Unicode code points. No code point of the general categories Cc (control), Cf (format), Cs (surrogate), Zl (line separator) or Zp (paragraph separator). |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |

The encoded object has at most 1024 bytes. The agent ignores other keys. A hello that breaks a rule fails the handshake.

The agent shows the name in a terminal and in prompts at the computer, so the name rule keeps escape sequences and hidden characters out. A client makes the name from any text with these steps, in this order:

1. Remove each code point of the five categories.
2. Remove U+0020 spaces at both ends.
3. Keep the first 100 code points, then remove U+0020 spaces at the end again.
4. If nothing is left, use ``Unknown device``.

### Secure channel records

After the handshake, each side sends only records.

* A record is one Noise transport message: AES-256-GCM with the cipher key of its direction, the Noise counter as the nonce, and empty associated data.
* A record has at most 65,535 bytes, which is the Noise limit. The 16-byte tag is part of that size.
* The counter starts at 0 in each direction and grows by 1 for each record. It is not on the wire. So the receiver accepts records only in strict order: a changed, replayed, dropped or reordered record fails the tag check.
* A record that fails any check closes the connection with ``4021``. The side that found the fault stops using the channel. The device then reconnects with a new handshake.
* The relay must never drop a record of a secure connection. When a queue for such a connection is full, the relay closes the connection with ``4025``.
* A sender puts the records of one message on the wire together and in order. Two senders on one connection must not mix their records.

The plaintext of a record is one kind byte and a body.

| Kind | Value | Body |
|------|-------|------|
| Final | ``0x00`` | The last or only fragment of a message. 0 to 65,518 bytes. |
| More | ``0x01`` | A fragment that is not the last one. Exactly 65,518 bytes. |
| Ping | ``0x02`` | 8 bytes: a count (see [Secure channel liveness](#secure-channel-liveness)). The record carries no message. |

The first record in each direction is a final record: the [open request](#secure-channel-first-records) or the open result. So a side holds at most 65,518 bytes for a connection that is not open yet.

### Secure channel liveness

The relay can hold a record back and deliver it later. Without a limit, it could deliver an old input or an old request at a moment of its choice. So each side confirms, inside the channel, what it received.

* The body of a ping is the number of records that the sender of the ping has received on this connection, as a 64-bit big-endian integer. The number counts every kind of record.
* A count confirms the records that the other side sent before it: a count of ``n`` confirms the first ``n`` records.
* After its first record, each side sends a ping every 30 seconds.
* A side closes the connection with ``4027`` when a record that it sent 90 seconds ago is still not confirmed. It then stops using the channel, so a record that arrives later has no effect.
* A count is never lower than the count before it, and never higher than the number of records that the receiver of the ping has sent. A different count closes the connection with ``4021``.
* A ping can arrive between the fragments of a message. A side also sends a ping when the [flow control](#secure-channel-flow-control) rule asks for one.
* Both sides measure these times with a clock that keeps counting while the computer or the device sleeps, and each side checks the limit at once when it wakes. So a record that the relay held over a sleep has no effect. The agent closes every connection with ``4027`` when it finds that the computer slept.
* Each side also checks the limit before it opens a record. After a wake, a held record can arrive before the wake check runs. A ping that arrives after the limit does not confirm the records that were too old.
* So the relay can delay a record by about 90 seconds at most. It can also cut a connection after any record. A device cannot tell such a cut from a network fault.

### Secure channel flow control

A confirmation travels only in a ping. Without a rule, a long message on a slow link stays unconfirmed past the 90-second limit, and the connection closes again after each reconnect. So each side limits what it has on the wire, and each side confirms early while a lot arrives.

| Name | Value |
|------|-------|
| Window | 524,288 bytes |
| Confirm step | 131,072 bytes |

All sizes are whole records as they are on the wire.

* **Receiver.** When the records that a side received since its last ping total the confirm step or more, it sends a ping at once. It does not wait for the 30-second timer.
* **Sender.** A side does not put a final or a "more" record on the wire while the records that it sent and that are not confirmed total the window or more. It waits for a ping. A ping is never held back, and a side still sends its own pings while it waits.
* A side encrypts each fragment just before the fragment goes out. So a ping can take the next counter between two fragments of a long message.
* The 90-second limit of a record starts when the record goes on the wire, not when its message entered a queue.
* A link that moves less than about 8 KiB each second cannot carry a long message inside the limit. The connection then closes with ``4027``.

### Secure channel fragments

* A message of at most 65,518 bytes travels in one final record.
* A longer message is cut into fragments of 65,518 bytes. Each fragment but the last travels in a "more" record. The last fragment travels in a final record. So each message has exactly one encoding.
* The receiver joins the bodies in order. A final record gives the complete message.
* A message has at most 16,777,216 bytes (16 MiB).
* The receiver closes with ``4021`` for: an empty plaintext, an unknown kind, a "more" record whose body is not full, an empty final record after a "more" record, a message over the limit, a first record that is not a final record, and a ping whose body does not have 8 bytes.

### Secure channel first records

The first message in each direction opens the connection. Both are JSON objects in one final record, for every purpose.

**Open request** (device → agent, the first device message):

| Field | Type | Rule |
|-------|------|------|
| ``device_id`` | string | The relay device ID of this device: 36 characters in the form ``xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`` with hex digits. The agent stores it in the device list. A different form gives ``open_refused``. |
| ``pairing_secret`` | string, optional | The one-time pairing secret, 64 hex characters. Allowed only on a ``requests`` connection, and only when the device enrols at pairing. |
| ``approval_ticket`` | string, optional | An [approval ticket](#secure-channel-approval-ticket) for this agent, 1 to 1,024 characters. The agent reads it only on a ``requests`` connection, and only when the device key is not on the device list. A request never has both a pairing secret and a ticket. |

**Open result** (agent → device, the first agent message):

| Field | Type | Rule |
|-------|------|------|
| ``ok`` | boolean | ``true`` when the agent accepts the connection. |
| ``error`` | string | Present when ``ok`` is ``false``. One of the codes below. |
| ``reason`` | string | Present with the error ``approval_refused``. One of the reasons in [Secure channel approval ticket](#secure-channel-approval-ticket). |

| ``error`` | The agent then closes with | Meaning |
|---------|----------------------------|---------|
| ``device_not_enrolled`` | ``4022`` | The device key is not on the device list, and the request has no pairing secret and no approval ticket that the agent reads. |
| ``pairing_refused`` | ``4023`` | The pairing secret is wrong, used or expired, or it came on a connection that is not a ``requests`` connection. |
| ``approval_refused`` | ``4023`` | The approval ticket is not valid for this device at this agent. ``reason`` says why. |
| ``browsers_refused`` | ``4024`` | The agent refuses browsers, and this device is a browser (see [Secure channel browser setting](#secure-channel-browser-setting)). |
| ``open_refused`` | ``4024``, or ``4020`` when the handshake used an agent key that ``key replace`` replaced since | The open request is not valid (for example, it has a pairing secret and an approval ticket), or the agent cannot serve this connection (for example Auto Scan is not configured, or the device list is full). |

Rules:

* The agent enrols a device and uses up the pairing secret only after the open request with that secret opened correctly. The agent keeps only a hash of the secret.
* The agent enrols a device with an approval ticket only after the open request with that ticket opened correctly and the ticket passed every check. The agent keeps no record of a ticket.
* An agent from before approval tickets does not know ``approval_ticket`` and ignores it. Its answer to a device that is not on the list is ``device_not_enrolled``.
* The agent sends the open result before any other message. After a refusal it sends nothing more and closes.
* A device can send messages directly after the open request. The agent drops them when it refuses the connection.
* The open result arrives inside the channel, so the device can trust it. A close code comes from the relay and is only a hint (see [Secure channel close codes](#secure-channel-close-codes)).
* Both sides ignore keys that they do not know.
* The agent does not show or log the ``device_id`` of an open request that it refused.
* A side that cannot read an open request, an open result, or a later JSON message as JSON closes the connection with ``4021``.

### Secure channel request channel

A ``requests`` connection replaces the HTTP proxy route ``/proxy/{agent_id}/…`` for one agent. It carries the same requests and the same responses, with one exception (see the last rule below). After the first records, each message is one JSON object.

**Request** (device → agent):

| Field | Type | Rule |
|-------|------|------|
| ``request_id`` | string | 1 to 64 characters from ``[A-Za-z0-9._:-]``. The device makes it from at least 128 random bits. |
| ``method`` | string | ``GET``, ``POST``, ``PUT``, ``PATCH`` or ``DELETE``. |
| ``path`` | string | The agent API path, for example ``/api/sessions``. |
| ``query`` | object, optional | The query parameters as strings. |
| ``body`` | any JSON, optional | The request body. |

**Response** (agent → device):

| Field | Type | Rule |
|-------|------|------|
| ``request_id`` | string | The ID of the request. |
| ``status`` | integer | The HTTP status that the proxy route returns today. |
| ``body`` | any JSON, optional | The response body. Absent for ``204``. |

Rules:

* Status codes and error bodies stay as they are on the proxy route.
* Several requests can be open at one time. Responses can arrive in any order.
* **The agent runs a request ID one time only.** It keeps the request IDs of each device key for at least 10 minutes, across connections. For an ID that it has seen, it runs nothing and answers ``409`` with the body ``{"detail": "duplicate_request"}``.
* A device waits 30 seconds for a response, the same limit as the proxy route. After that it reports ``504`` to its caller.
* When the connection closes, the device reports ``503`` for each open request. It can send such a request again with the **same** ``request_id`` on the next connection. A ``409`` ``duplicate_request`` then tells it that the agent ran the request and the response was lost. The device reads the current state again.
* A large body travels as [fragments](#secure-channel-fragments).
* **Exception: custom agent types.** On the proxy route the relay adds ``resolved_command`` and ``resolved_name`` to a session create for a ``custom_<id>`` type. The relay cannot change a request on the request channel, so the agent removes both fields from every request-channel body. An agent with [its own list of custom agent types](#custom-agent-types-on-the-agent) takes the command from that list. An older agent answers such a session create with ``400``.

### Secure channel device list

The agent keeps one record for each enrolled device. The agent's list is the authority: the relay cannot add or remove a record.

| Field | Type | Meaning |
|-------|------|---------|
| ``device_key`` | string | The device public key, 64 hex characters. It identifies the record. |
| ``name`` | string | The name from the device hello of the latest valid open request. The agent writes a new name at once, logs one audit line for the change, and sends ``secure_devices.changed``. So a device that changes how it names itself (for example after an update of the app) shows the new name on each computer after its next connection. |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |
| ``device_id`` | string | The relay device ID from the open request. |
| ``added_at`` | string | When the agent enrolled the device. ISO 8601, UTC. |
| ``added_by`` | string | ``pairing`` (a QR scan or a pairing link at the computer) or ``approval`` (an add order or an [approval ticket](#secure-channel-approval-ticket) from an enrolled device). |
| ``approved_by`` | string or null | For ``approval``, the ``device_key`` of the device that gave the order or made the ticket. Else ``null``. |
| ``last_seen_at`` | string or null | The time of the last valid open request from this device. ISO 8601, UTC. |

When a device is removed from the list, the agent closes every connection of that device key at once. The agent also checks the list again before it runs each request, so a removed device cannot finish work on a connection that the relay keeps open. The file also keeps [removal records](#secure-channel-device-management), so a late add order or an approval ticket from before the removal cannot bring a removed device back.

### Secure channel close codes

These codes are in the application-private range, next to the codes in [Application-level WebSocket close codes](#application-level-websocket-close-codes).

| Code | Name | Who closes | Meaning |
|------|------|------------|---------|
| 4020 | ``SECURE_CHANNEL_HANDSHAKE_FAILED`` | Device or agent | A handshake message has a wrong length, cannot be decrypted, has a hello that is not valid, or did not arrive in time. Causes include a different agent key, a different prologue and a different channel version. Also: the agent closes the connections whose handshake used an agent key that ``key replace`` replaced. |
| 4021 | ``SECURE_CHANNEL_RECORD_INVALID`` | Device or agent | A record failed its tag check, is too long, broke a rule for fragments, pings or the first record, or holds a message that is not valid JSON where JSON is required. |
| 4022 | ``SECURE_CHANNEL_DEVICE_NOT_ENROLLED`` | Agent | Open result ``device_not_enrolled``. |
| 4023 | ``SECURE_CHANNEL_PAIRING_REFUSED`` | Agent | Open result ``pairing_refused`` or ``approval_refused``. |
| 4024 | ``SECURE_CHANNEL_OPEN_REFUSED`` | Agent | Open result ``open_refused``. Also: the agent closed a new connection because too many connections wait for an open request. That case has no open result, and the device tries again later. |
| 4025 | ``SECURE_CHANNEL_QUEUE_FULL`` | Relay or agent | A queue of this secure connection is full. No record is dropped. |
| 4026 | ``SECURE_CHANNEL_REQUIRED`` | Relay | The agent is in [strict mode](#secure-channel-strict-mode) and refuses a connection that is not a secure channel. The relay closes such a plaintext connection for the agent. |
| 4027 | ``SECURE_CHANNEL_TIMEOUT`` | Device or agent | An open request or an open result did not arrive in time, or a record was not confirmed in time (see [Secure channel liveness](#secure-channel-liveness)). |
| 4028 | ``SECURE_CHANNEL_UNAVAILABLE`` | Relay | The agent's tunnel does not serve secure connections (an older agent, or an agent that cannot read its key store). |

The relay also uses ``4012`` (agent offline for a moment) on a secure connection: the agent's tunnel closed or was replaced. The device connects again with a new handshake.

The agent cannot close the device's WebSocket itself. It asks the relay to close it with the code.

A close code is not authenticated: the relay can send any code. So a device follows these rules for every code:

* It never sends plaintext to an agent because of a close code.
* It never deletes or replaces its device key or a pinned agent key because of a close code.
* It shows "this device is not enrolled" as a fact only after an open result said so.

### Secure channel downgrade and pin rules

These rules keep the relay from moving a device back to plaintext or to a different key.

* A device that has a pinned agent key for an agent opens only secure connections to that agent. Nothing that the relay sends changes this: not a close code, not a missing capability, and not an error.
* A device that cannot read its key store opens no connection that is not secure. A key store reports "cannot read" as an error. It does not report it as "no key".
* A device never takes an agent key from the relay.
* A device replaces a pinned agent key only when the user pairs that computer again. A pairing that brings a different key for an agent that is already pinned needs the user's confirmation first.
* A device never makes a new device key in place of one that it cannot read.
* Until an agent is in strict mode, it still accepts proto-v7 connections that are not secure. Only strict mode gives the full protection against a relay that sends its own requests.

### Secure channel limits

The relay still sees the length and the time of each record, and the account, agent, device and session IDs of each connection. It can delay a record within the liveness limit, and it can close a connection at any time.

### Secure channel test vectors

The vectors are in ``tests/protocol_fixtures/secure_channel/``. Every key in them exists only for tests.

| File | Content |
|------|---------|
| ``noise_ik_public.json`` | Published vectors for ``Noise_IK_25519_AESGCM_SHA256`` from two open-source Noise implementations. They prove the pattern. |
| ``handshake.json`` | Mobaide vectors: prologues, complete handshakes with the first records, handshake messages that each side must refuse, and device names before and after the cleaning steps. |
| ``records.json`` | Mobaide vectors: one stream of messages and a ping with their records and fragments, and record sequences that the receiver must refuse. |
| ``device_link.json`` | Mobaide vectors for [device approval](#secure-channel-device-approval): approval codes to encode and to parse, sealed agent keys, and sealed values that the new device must refuse. |
| ``approval_ticket.json`` | Mobaide vectors for the [approval ticket](#secure-channel-approval-ticket): ticket keys, tickets with their open requests, and open requests with the open result that the agent must give. |

The handshake vectors also hold pings with their counts.

``mobaide_agent/tests/secure_channel_vectors.py`` builds the Mobaide files from the Python implementation. An independent Noise implementation checked that output during development. A change to this chapter changes the vectors in the same pull request.

The agent implements both sides of the handshake. A client implements only the device side, so it skips the list ``rejected_message_1``.

Only the agent opens a ticket, so a client skips the list ``agent_cases`` of ``approval_ticket.json``. The fixed nonce of the ticket vectors exists only there: a device makes a new random nonce for each ticket. A browser makes no ticket. The web client checks the form of each ticket and builds each open request.

### Secure channel version constants

Introduced: 2026-12-01.

| Component | Setting |
|-----------|---------|
| Python support: both ``mobaide_agent`` and ``central_server`` | ``PROTOCOL_VERSION = 8``, ``SUPPORTED_PROTOCOL_VERSIONS = (6, 7, 8)``, ``MIN_CLIENT_PROTOCOL_VERSION = 6``, ``SECURE_CHANNEL_MIN_PROTOCOL_VERSION = 8`` |
| Android, iOS, web | ``APP_PROTOCOL_VERSION = 8`` |

* The relay still accepts proto-v6 and proto-v7 agents, and apps from before the secure channel. They use the plaintext paths of proto-v7, which do not change.
* Deploy the relay first, then the agent, then the clients. A proto-v8 agent that meets a relay without proto-v8 is closed with ``4002`` and waits.
* An agent tells the relay that it serves secure connections with ``"secure_channel": true`` in the ``capabilities`` of its tunnel ``auth`` message. The relay opens a secure connection only to a tunnel that negotiated version 8 or higher and sent this capability.
* A client reads ``agent_protocol_version`` from ``GET /api/agents`` as a hint: 8 or higher means "this computer can use the secure channel". The hint only selects the text that the client shows. It never selects plaintext for a paired device (see [Secure channel client rules](#secure-channel-client-rules)).

### Secure channel relay route

A device opens each secure connection on one relay route:

```text
wss://<relay>/relay/ws/secure/{agent_id}/{purpose}?token=<mobile access token>[&session_id=<id>]
```

* ``purpose`` is the name from the purpose table: ``session_io``, ``sessions_list``, ``events``, ``autoscan`` or ``requests``.
* ``session_id`` is present for ``session_io`` only. It has at most 255 bytes.
* The token and the account checks are the same as on the proto-v7 routes ``/relay/ws/…``, with the same close codes (``4001``, ``4003``, ``4010``, ``4012``).
* The relay closes with ``1003`` for an unknown purpose or a wrong ``session_id``, with ``1009`` for a binary message over 65,535 bytes, and with ``4028`` when the agent's tunnel does not serve secure connections.
* The relay ignores a text message from the device.

The relay gives the connection a **connection ID** (32 hex characters). The device never sees it. Between the relay and the agent, every message of the connection travels in a tunnel envelope of the channel type ``0x20`` (``CH_SECURE``). The envelope's session ID field holds the connection ID, and its payload is the WebSocket binary message, unchanged.

Control messages on the tunnel (``CH_CONTROL``, JSON):

| Message | Direction | Fields | Meaning |
|---------|-----------|--------|---------|
| ``secure_open`` | relay → agent | ``connection_id``, ``purpose``, ``session_id`` (for ``session_io``) | A device connection opened. The agent now waits for handshake message 1. The purpose and the session ID are hints for the prologue only. |
| ``secure_close`` | relay → agent | ``connection_id`` | The device connection is gone. |
| ``secure_close`` | agent → relay | ``connection_id``, ``code`` | Close the device connection with this code, after the frames that the agent sent before. The relay accepts ``4020`` to ``4027`` and ``4012``; it uses ``1000`` for any other value. |
| ``plaintext_streams`` | relay → agent | ``events``, ``sessions_list`` (counts), ``sessions`` (session ID → count) | How many plaintext clients listen to each stream of this agent. See [Secure channel in compatible mode](#secure-channel-in-compatible-mode). |

Rules:

* The relay sends ``secure_open`` before the first envelope of a connection, and keeps the order of the envelopes of each connection.
* The relay never drops an envelope of a secure connection. The queue from the agent to one device holds at most 4,096 frames and 24 MiB. The frames from all devices that wait for one agent hold at most 32 MiB. Over a limit, the relay closes that device connection with ``4025``.
* The agent closes with ``4025`` too: when a device sends frames faster than the agent can read them (1,024 frames wait), when a device leaves 64 "too many requests" answers of the request channel unread, and when a chat session is too far ahead of the device.
* When the agent's tunnel closes or a new tunnel replaces it, the relay closes every secure connection of that agent with ``4012``. The device connects again.
* The agent answers an envelope for a connection ID that it does not know with ``secure_close`` and the code ``4012``.
* An agent that cannot read its key store answers each ``secure_open`` with ``secure_close`` and the code ``4024``. It makes no new key in place of the one it cannot read.
* After ``mobaide-agent key replace``, the running agent uses the new key for each new handshake, and within a few seconds closes every connection of the old key with ``4020``, never with ``4022``. So a device of the old key shows "This computer's key changed", not "This device was removed".

### Secure channel in compatible mode

In compatible mode, an agent serves the secure channel and the proto-v7 plaintext paths together. [Strict mode](#secure-channel-strict-mode) turns the plaintext paths off.

* **Session I/O.** After the open result, the agent sends the same frames as a proto-v7 attach: the state frame, ``FRAME_REPLAY``, the output chunks, ``FRAME_REPLAY_END``, and then the live frames. They go only to the device that opened the connection. When a device is more than 4 MiB of output behind, the agent does not send output with holes: it sends the same attach frames again on the same connection, with the current state of the session. For a chat session it closes the connection with ``4025`` instead, because the replay does not hold a chat timeline. The client connects again and sends ``sync``. For a session that the agent does not have, the open result is still ``ok``, and the agent sends the state frame ``stopped``, as on the plaintext path.
* **Session list.** The agent sends the current list, then each update.
* **Events.** The agent first sends the snapshot events (``sessions.changed``, ``projects.changed``, ``voice.changed``, ``agent_settings.changed``) to this device only, then each event.
* **Auto Scan.** One stream for each connection, with the same messages as the proto-v7 stream. The agent refuses the connection with ``open_refused`` when Auto Scan is not configured or too many streams are open.
* **Requests.** See [Secure channel request channel](#secure-channel-request-channel). Two more answers exist: ``429`` with ``{"detail": "too_many_requests"}`` when the agent holds 20,000 request IDs of the last 15 minutes for this device key, and ``503`` when 64 requests of one connection wait.
* **Plaintext only on demand.** A relay that sends ``"plaintext_streams": true`` in the ``capabilities`` of ``auth_ok`` reports its plaintext listeners: it sends ``plaintext_streams`` after ``auth_ok`` and each time a plaintext client of this agent connects or leaves. Each message holds all counts. While a count is zero, the agent sends that stream (the output of one session, the session list, or the events) only inside secure connections. So the traffic of a session that only enrolled devices use does not pass the relay in plaintext. A ``mobile_session_attach`` or ``request_events_snapshot`` notice also counts as one listener, in case a count message was lost. A relay without this capability gets every stream, as in proto-v7.
* **A removed device.** ``mobaide-agent devices remove`` and a remove order from an enrolled device (see [Secure channel device management](#secure-channel-device-management)) end the secure channel of a device. In compatible mode, a device with a valid relay token still reaches the plaintext paths. To block a lost device fully, the user also removes it from the account, or turns strict mode on. A client says this when the user removes a device from the list of a computer that is not in strict mode. In the same way, the browser setting refuses only the secure connections of browsers while the computer is not in strict mode, and the client says so under the setting.
* **Limits of compatible mode.** The agent still trusts the relay on the plaintext paths. So a relay that an attacker controls can ask for a plaintext stream, send its own requests, and show a paired computer under a new agent ID, for which no device has a pin. Only [strict mode](#secure-channel-strict-mode) removes these limits. A device shows each computer that it reaches in plaintext as "Not encrypted".
* **Notifications and custom agent types.** In compatible mode the agent still adds the plaintext copy of each alert to the wake notice (see [Secure channel alerts](#secure-channel-alerts)), and a ``resolved_command`` of the relay still starts a type that the agent does not have (see [Custom agent types on the agent](#custom-agent-types-on-the-agent)).
* A request that started runs to its end when its connection closes. Its response is lost, and a repeat with the same ID gets ``409``.
* The agent keeps the request IDs in memory. They do not survive an agent restart, so a device does not send a request that is not a ``GET`` again by itself.
* The agent writes each request-channel call that is not a ``GET`` to its audit log with the device key prefix, the device name and the platform. It also records each enrolment.

### Secure channel pairing code version 2

Version 2 of the pairing QR and of the pairing link carries the agent key and a one-time pairing secret. The agent adds both on the computer. The relay never receives them.

```text
MOBA2|{relay_url}|{nonce}|{trust_key_fp}|{exp_unix}|{agent_key}|{pairing_secret}|{agent_id}
```

| Field | Rule |
|-------|------|
| ``relay_url``, ``trust_key_fp``, ``exp_unix`` | As in ``MOBA1`` (docs/qr-pairing.md). |
| ``nonce`` | The relay's pairing nonce, or empty. |
| ``agent_key`` | The agent public key, 64 lowercase hex characters. |
| ``pairing_secret`` | 32 random bytes, 64 lowercase hex characters. One use. |
| ``agent_id`` | The agent ID (1 to 64 characters from ``[A-Za-z0-9_-]``), or empty. |

Exactly one of ``nonce`` and ``agent_id`` is present. So there are two kinds of code:

* **Pairing code** (``nonce`` present). The computer is not paired yet. The device claims the nonce at the relay as for ``MOBA1``, takes the ``agent_id`` from the claim response, and then enrols.
* **Enrolment code** (``agent_id`` present). The computer is already paired. ``mobaide-agent devices add`` shows it. The device must be signed in to the account that owns the agent: the agent ID must be in the agent list of that account. It makes no relay claim. The ``relay_url`` of an enrolment code refuses nothing, because a client often knows the same relay under a different URL. It only selects the error text when the agent is not in the list.

To enrol, the device opens a ``requests`` connection to the agent with the ``agent_key`` of the code as the agent key, and sends the ``pairing_secret`` in the open request. When the open result is ``ok``, the device pins the agent key.

Rules:

* The text has exactly eight fields. ``tests/protocol_fixtures/pairing/qr_payload_v2.json`` pins the parse rules for all four implementations.
* A client reads ``MOBA1`` and ``MOBA2``. Where it accepts a code, it also accepts the link form.
* The link form is ``{web origin}/pair#{base64url(code), no padding}``, as for ``MOBA1``. The fragment never reaches a server. The web page removes the fragment from the address bar and from its own storage before it uses the code, and never logs it.
* Each code that the agent shows has its own pairing secret. The agent stores only the SHA-256 hash of the secret and the expiry. The secret expires 120 seconds after ``exp_unix``, because the device connects to the agent after its relay claim.
* An enrolment code lives 10 minutes.
* The agent shows ``MOBA2`` for a new pairing. The setting ``MOBAIDE_AGENT_PAIRING_QR_VERSION=1`` in its environment or its env file brings back ``MOBA1``, which an app from before the secure channel needs: such an app cannot read ``MOBA2``. An enrolment code is always ``MOBA2``. Older agents showed ``MOBA1`` unless the setting was ``2``.
* A code holds a secret. No component writes a ``MOBA2`` text or a pairing link to a log. The agent service prints a ``MOBA2`` pairing code only to a terminal; to its log it writes that a code is ready, and ``mobaide-agent show-qr`` shows the code.
* The relay supplies ``exp_unix`` of a pairing code. The agent lets a pairing secret live at most 15 minutes, plus the 120 seconds.
* An agent ID has 1 to 64 characters from ``[A-Za-z0-9_-]``. The agent refuses a credential push with a different agent ID, and a client refuses such an ID wherever it meets one.

### Secure channel client rules

A device keeps, for each agent ID, at most one pinned agent key. These rules give every client the same behaviour.

| The device has | The agent says (hint) | The device does | The device shows |
|----------------|-----------------------|-----------------|------------------|
| A pinned key | Anything | Opens only secure connections. Sends every agent API call on the request channel. | "Encrypted" |
| No pinned key | Version 8 or higher | Uses the proto-v7 plaintext paths. | "Not encrypted. Secure this computer." with the steps to scan an enrolment code |
| No pinned key | Version 7 or lower | Uses the proto-v7 plaintext paths. | "Not encrypted. Update Mobaide on your computer." |
| A key store that it cannot read | Anything | Opens no connection to an agent. | That the keys cannot be read, and how to try again |

* **Device key.** The device makes its key at the first sign-in after the update, one key for each account. An explicit sign-out and an account deletion that the user asks for on this device delete the key and the pinned agent keys of that account. An expired session keeps them. A close code or a server message alone never deletes them. Enrolment reads the device key and never makes one. Before an explicit sign-out of an account that has a pinned agent key, the client asks first. It says that the device loses its encrypted access to the computers, and how to get it back: an approval from a phone, or a code from ``mobaide-agent devices add`` at the computer.
* **One decision for the whole device.** The relay supplies the user ID at sign-in. So a pin for an agent ID under any account on this device forbids plaintext to that agent. When the signed-in account has no pin for it, the device opens no connection to that agent and shows "This computer is secured by another account on this device." with the steps to scan a code. A user ID that is missing or not valid, or keys that are not loaded yet, also mean that the device opens no agent connection.
* **IDs.** A client treats an agent ID and a session ID as values. It refuses an agent ID that does not match ``[A-Za-z0-9_-]{1,64}``. It percent-encodes a session ID in a path and refuses one that is empty, is ``.`` or ``..``, has more than 255 bytes, or holds ``/``, ``?``, ``#`` or a control character. A user ID is valid when it matches ``[A-Za-z0-9_-]{1,64}``. A client that decides between the secure route and the plaintext route from a URL refuses a URL that it cannot read. It never sends such a request in plaintext.
* **Pairing order.** After a pairing code or an enrolment code, the device completes the ``requests`` connection with the pairing secret before it opens any other connection to that agent. While a device holds an [approval ticket](#secure-channel-approval-ticket) for an agent, it completes the ``requests`` connection with the ticket in the same way.
* **Pin.** The device pins the agent key from a code only after the open result ``ok`` of that connection. A key from a [device approval](#secure-channel-device-approval) is pinned at once. When a different key is already pinned for the agent ID, under any account on this device, the device asks the user before it pins the new key. The question names the computer and shows the fingerprint of the saved key and of the new key.
* **Browsers refused.** The open result ``browsers_refused`` means that the agent refuses browsers. The device keeps its pin, opens no plaintext connection, and shows "This computer does not accept browsers" with the steps to allow them: from an enrolled phone, or with ``mobaide-agent devices browsers allow`` at the computer.
* **Paste box.** Android, iOS and the web each have a field that takes a pairing code, an enrolment code or a pairing link as text (decision D10). On Android and iOS it also takes an [approval code](#secure-channel-device-approval). The web field explains that a browser cannot approve.
* **Refused.** The open result ``device_not_enrolled`` means that the agent no longer lists this device. The device keeps its pin, opens no plaintext connection, and shows "This device was removed from this computer" with the steps to scan a new code. A device that holds an approval ticket for the agent, or waits for a queued approval, shows the text of [Secure channel device approval](#secure-channel-device-approval) instead.
* **Approval refused.** The open result ``approval_refused`` means that the ticket of this device does not work at this agent. The device deletes the ticket, keeps its pin, opens no plaintext connection, and shows the reason in plain words with two ways in: a new approval from a phone, or a code from ``mobaide-agent devices add`` at the computer.
* **Key changed.** A handshake that fails three times in a row while the agent is online means that the device cannot prove the agent. The device shows "This computer's key changed" with the steps to pair again at the computer. It keeps trying with its normal backoff. Before the third failure it shows only its normal reconnect text.
* **Custom agent types.** An agent with the capability ``custom_agent_types`` starts its own types on the request channel (see [Custom agent types on the agent](#custom-agent-types-on-the-agent)). An older agent answers a session create for a custom agent type with ``400`` and the detail ``Custom agent types can only be launched through the relay`` on the request channel. For exactly this answer the client shows "Update Mobaide on this computer to start custom agent types." It does not send that request in plaintext.
* **Strict mode.** A device without a pin for an agent in strict mode follows the client rules of [Secure channel strict mode](#secure-channel-strict-mode).
* **Prompt for a device without a key.** The row line of a computer stays the lasting reminder. In addition, a client shows one prompt when the signed-in device first sees a computer with no pin under any account on this device, that can use the secure channel (version 8 or higher) or is in strict mode (the list hint or a refusal), and for which the device holds no approval ticket and waits for no queued approval. The prompt names all such computers: those that the device reaches without encryption, and those that refuse it. While the prompt is open, a computer whose mode changes moves to the other group; a new computer waits for the next prompt. Its choices, in this order: "Approve from your phone" (one approval covers every computer that the phone uses, also a computer that is offline), "Use a code from the computer" (``mobaide-agent devices add``), "Not now". Every choice marks the named computers as asked. When the app closes the prompt with no choice, for example to open a session from a notification, the prompt opens again on the next home screen. The device keeps the asked computers for each account with the keys of the account, so an explicit sign-out clears them: a new sign-in asks again, and a computer that appears later asks once. A computer that is too old, and a device whose key store cannot be read, get no prompt. The prompt opens only on the home screens of the app, not over a session or a pairing, enrolment or approval flow. The prompt is help for the user and no protection: only [strict mode](#secure-channel-strict-mode) refuses plaintext.
* **Pairing result.** After a device pairs a new computer with a pairing code, and ``GET /api/devices`` lists other devices of the account, the pairing result adds one line. On a phone it says that the other devices need an approval for this computer, and that each one chooses "Approve from your phone". In a browser it names the code from ``mobaide-agent devices add`` instead, because a browser cannot approve. A new computer gets the other devices of the account only in this way: one approval scan, or one code, on each.
* **Requests.** The device keeps one ``requests`` connection for each agent that it talks to. It opens the connection again when it is needed. It applies the 30-second limit and the ``503`` and ``409`` rules of the request channel. After a connection that did not open, the device answers new calls with the same ``503`` for a while instead of opening a connection for each call: 30 seconds after ``device_not_enrolled``; after failed handshakes in a row, 1 second, doubled after each one, up to 30 seconds. A connection that opens, or a new pin, ends the wait.
* **Liveness.** After the open request, the device sends a ping every 30 seconds and closes with ``4027`` when a record that it sent 90 seconds ago is not confirmed. Its clock counts the time that the device or the page was asleep. It puts records and pings on the wire through one writer.
* **Fingerprint.** A client shows the fingerprint of a pinned agent key as the SHA-256 hash of the 32 key bytes: 64 lowercase hex characters in 16 groups of four, with one space between groups. ``mobaide-agent key`` prints the same text at the computer.
* **Browser.** The secure channel needs X25519 in Web Crypto: Chrome or Edge 133, Firefox 130, Safari 17. An older browser shows "Update your browser" for a pinned agent.

### Secure channel commands at the computer

A person at the computer is the root of trust. These commands change the files that the running agent reads. No message from the relay can do the same. An enrolled device can change the device list and the settings only with [orders](#secure-channel-device-management).

| Command | Effect |
|---------|--------|
| ``mobaide-agent devices`` | Lists the enrolled devices: name, platform, the start of the device key, when added, when last seen. |
| ``mobaide-agent devices add`` | Shows an enrolment code as a QR, a text line and a link, and waits until a device uses it. |
| ``mobaide-agent devices remove <number or key start>`` | Removes a device. The running agent closes its connections within a few seconds. |
| ``mobaide-agent devices browsers [allow\|refuse]`` | Shows or changes the [browser setting](#secure-channel-browser-setting). |
| ``mobaide-agent key`` | Prints the fingerprint of the agent key. |
| ``mobaide-agent mode [strict\|compatible]`` | Shows or changes the [mode](#secure-channel-strict-mode). It asks before it turns strict mode on while no device is enrolled. While browsers are allowed, it also offers to refuse them; ``--keep-browsers`` keeps them allowed. |
| ``mobaide-agent key replace`` | Makes a new agent key, removes every device, and restarts the agent. The running agent uses the new key within a few seconds, also with ``--no-restart``. Each device shows "This computer's key changed" and must pair again. |
| ``mobaide-agent pair-qr``, ``show-qr``, ``re-pair`` | Show a pairing code, as before. The code is ``MOBA2``, or ``MOBA1`` with the version 1 setting. |

The agent keeps its key, the device list and the pairing-secret hashes in ``<prefix>/secure_channel/``, in files that only the owner can read. An update and a reinstall keep this folder. An uninstall deletes it. The agent makes its key at the first start.

### Secure channel device management

Introduced: 2026-12-08, in compatible mode. An enrolled device can list, add and remove the devices of an agent, and change the browser setting. It does so with **orders**: agent API calls that exist only on the [request channel](#secure-channel-request-channel). The relay cannot send them, because it cannot make a record. The HTTP proxy route and the agent's local HTTP port do not have these paths.

An agent that is older than this step answers each of these paths with ``404``. A client then tells the user to update Mobaide on that computer.

**Capability.** An agent that takes orders sends ``"device_orders": true`` in the ``capabilities`` of its tunnel ``auth`` message, next to ``"secure_channel": true``. The relay stores it as ``agents.supports_device_orders`` and writes it again on every handshake, so a downgrade clears it. ``GET /api/agents`` returns it as ``supports_device_orders`` (default ``false``). A client sends no add order in an approval, and no remove order in an account device removal, to an agent whose entry in the agent list has ``supports_device_orders: false``, and it queues none: that agent cannot read the order, now or later. The client tells the user to update Mobaide on that computer. Before it refuses, a phone loads the agent list again, because the online notice does not carry this value. An agent with no entry in the list (for example, when the list cannot be loaded) does not count as such an agent. The device list of a computer does not use this value: the agent itself served that list, so it takes orders. The relay controls this value. When it shows the capability for an old agent, the order gets ``404``, as without the capability. When it hides the capability for an agent that is up to date, the user reads "update this computer", and the approval and the account device removal send no order to that agent. The device list of that computer, and ``mobaide-agent devices remove`` at the computer, still remove the device.

**Read the device list:** ``GET /api/secure/devices``

```json
{
  "devices": [
    {
      "device_key": "<64 hex>",
      "name": "Pixel 8",
      "platform": "android",
      "device_id": "<relay device ID>",
      "added_at": "2026-12-08T10:00:00Z",
      "added_by": "pairing",
      "approved_by": null,
      "last_seen_at": "2026-12-08T10:05:00Z"
    }
  ],
  "refuse_browsers": false,
  "strict_mode": false,
  "this_device": "<64 hex: the device key of the caller>"
}
```

The fields of each device are the fields of the [device list](#secure-channel-device-list). ``strict_mode`` is the [mode](#secure-channel-strict-mode). An agent from before strict mode does not send it.

**Add order:** ``POST /api/secure/devices``

| Field | Type | Rule |
|-------|------|------|
| ``device_key`` | string | The public key of the new device, 64 lowercase hex characters. |
| ``name`` | string | The name of the new device, under the rule of the [device hello](#secure-channel-device-hello). |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |
| ``device_id`` | string | The relay device ID of the new device, in the form of the [open request](#secure-channel-first-records). |
| ``ordered_at`` | integer | Unix seconds on the approving device when the user approved. A queued order keeps its first value. |

| Status | Body | Meaning |
|--------|------|---------|
| ``201`` | ``{"device": {…}}`` | The agent added the device: ``added_by`` is ``approval``, and ``approved_by`` is the key of the caller. |
| ``200`` | ``{"device": {…}}`` | The key is on the list already. The record does not change. |
| ``400`` | ``{"detail": "invalid_device"}`` | A field breaks its rule. |
| ``400`` | ``{"detail": "device_list_full"}`` | The list has 64 devices. |
| ``403`` | ``{"detail": "browsers_refused"}`` | ``platform`` is ``web`` and the agent refuses browsers. |
| ``403`` | ``{"detail": "browsers_cannot_approve"}`` | The record of the caller has the platform ``web``. A browser cannot add a device. |
| ``409`` | ``{"detail": "order_out_of_date"}`` | ``ordered_at`` is more than 30 days before, or more than 1 day after, the clock of the agent. |
| ``409`` | ``{"detail": "device_removed_later"}`` | A removal record of this key or this device ID is not older than ``ordered_at``. |

**Remove order:** ``POST /api/secure/devices/remove``

The body has exactly one of ``device_key`` (64 lowercase hex characters) and ``device_id`` (a relay device ID), and ``ordered_at`` (Unix seconds on the device when the user gave the order). The agent removes each record with that value. The answer is ``200`` with ``{"removed": <count>}``. The count can be 0. A body that breaks this rule gets ``400`` ``{"detail": "invalid_device"}``. The agent closes every connection of a removed key at once, with ``4022``.

**Removal records.** A queued add order can reach the agent after a removal of the same device. So ``devices.json`` also keeps a removal record for each remove order and for each removal at the computer:

* A remove order by ``device_key`` records that key. A remove order by ``device_id`` records that device ID and the key of each record that it removed. Both record what they name, also when no record matched.
* The time of the record is ``ordered_at``, but never later than the clock of the agent. For a removal at the computer, it is the clock of the agent. One rule comes first: the time is never earlier than the ``ordered_at`` of the approval that enrolled a record that the removal removed. The agent keeps that ``ordered_at`` with the device record for this purpose, and a later pairing of the same key keeps it. So the clock of an approving device that is ahead cannot keep an approval valid after the removal.
* The agent keeps a record for 31 days, and at most 512 records. When it holds 512 records, it also refuses each approval whose ``ordered_at`` is not after the time of the oldest record that it holds: a record that left the list could have refused that approval.
* An add order for a key or a device ID that has a record with a time at or after ``ordered_at`` gets ``409`` ``device_removed_later``. An [approval ticket](#secure-channel-approval-ticket) for such a key or device ID gets ``approval_refused`` with the reason ``device_removed_later``.
* A remove order always runs. A late remove can only remove too much, and the user can approve the device again. When the clock of the approving device was ahead, the time of the removal record can be ahead of the clock of the agent. A new approval with an ``ordered_at`` at or before that time then gets ``device_removed_later``, and the user approves again after that time. A pairing at the computer reads no removal record.

**Change the settings:** ``PUT /api/secure/settings`` with one or both of ``refuse_browsers`` and ``strict_mode``, each ``true`` or ``false``. The answer is ``200`` with ``{"refuse_browsers": …, "strict_mode": …}``. A body with neither key, or with a value that is not a boolean, gets ``400`` ``{"detail": "invalid_settings"}``. A browser that turns strict mode off gets ``403`` ``{"detail": "browsers_cannot_weaken"}``, and nothing changes. See [Secure channel browser setting](#secure-channel-browser-setting) and [Secure channel strict mode](#secure-channel-strict-mode). An agent from before strict mode answers a body without ``refuse_browsers`` with ``400`` ``invalid_settings``. So a client sends ``strict_mode`` only to an agent whose device list has the key ``strict_mode``.

Rules:

* A client can send an order again with no harm. An add order for a key on the list changes nothing, and a remove order for a key that is gone removes nothing.
* An order that ends with ``5xx`` changed nothing. The agent then forgets its request ID, so the same order with the same request ID runs again and does not get ``409`` ``duplicate_request``.
* A device whose record has the platform ``web`` cannot send add orders. The relay operator serves the code of the web client, and a key that such code added would outlive the browser setting. A web client does not offer approval.
* The agent writes each order to its audit log with the key prefix, the name and the platform of the caller, and the key prefix of the changed device.
* A device can remove itself. Its connections then close with ``4022``, and the response can be lost. A client does not offer this action for its own key.
* The agent checks the device list before each order, as before each request.

**Device list notice.** When the device list, the browser setting or the mode changes, the agent sends this event within a few seconds on each open secure ``events`` connection. The cause can be an order, a pairing, or a command at the computer.

```json
{"type": "secure_devices.changed", "payload": {"devices": [ … ], "refuse_browsers": false, "strict_mode": false}}
```

The payload has the same ``devices``, ``refuse_browsers`` and ``strict_mode`` as ``GET /api/secure/devices``. The event never travels on a plaintext path, and it is not in the snapshot of a new events connection.

### Secure channel browser setting

The agent setting ``refuse_browsers`` (decision D6 of the rollout plan) is ``false`` by default. While it is ``true``:

* The agent refuses the open request of a device whose record has the platform ``web``. For a device that is not on the list yet (a pairing secret or an approval ticket), the platform of its hello decides. The open result is ``browsers_refused``, and the agent closes with ``4024``. A pairing secret stays unused, and a ticket stays valid.
* Within a few seconds, the agent closes each open connection of such a device with ``4024``.
* The agent answers an add order for the platform ``web`` with ``403`` ``browsers_refused``.
* The agent keeps the records of browsers. When the setting goes back to ``false``, they connect again.

The record decides, not the hello: a browser that enrolled as a browser stays refused, also when a later web client says that it is a phone. A new pairing of a key whose record has the platform ``web`` keeps the platform ``web``.

The platform is what a device says about itself, in its hello or in its approval code. An approval ticket holds the platform that the approving device showed, and the agent refuses a ticket whose platform is not the platform of the hello. The setting refuses the devices that said that they are browsers. It cannot find a browser that says that it is a phone. So the approving device shows the platform, and the user checks it against the device in hand.

The setting lives in ``<prefix>/secure_channel/settings.json``, next to the device list. ``mobaide-agent key replace`` does not change it. The command at the computer and an order from an enrolled device change it.

The same file holds the agent [mode](#secure-channel-strict-mode). The agent's device-code pairing (``mobaide-agent pair --code``) refuses to run while the mode is ``strict``, because a typed code carries no agent key (decision D10).

### Secure channel device approval

An enrolled device can approve a new device of the same account. The new device then gets the keys of the agents, and an [approval ticket](#secure-channel-approval-ticket) for each agent that reads tickets. The new device brings each ticket to its agent itself. So the work of the approving device ends when the user approves, also for a computer that is offline. An agent that reads no tickets gets an add order from the approving device. The relay carries the agent keys and the tickets from the approving device to the new device, but it cannot read or change them.

```text
new device                     relay                      approving device           agent
  | POST /api/device-links ---> |                                 |                        |
  | <-- link_id --------------- |                                 |                        |
  | shows the approval code (QR and text) ===== scan or paste ===> |                        |
  |                             | <-- PUT sealed agent keys ----- |                        |
  |                             |     and tickets                 |                        |
  | GET /api/device-links/{id}  |                                 |                        |
  | <-- sealed agent keys ----- |                                 |                        |
  | opens them with the link secret, pins each agent key, stores each ticket               |
  | -- requests connection: open request with approval_ticket ---------------------------> |
  | <-- open result ok -------------------------------------------- device enrolled ------ |
```

The new device tries the last two steps again with its normal reconnect backoff until the computer is online. For an agent that reads no tickets, the approving device sends an add order on its own request channel before the ``PUT`` (step 3 of **Approving device**).

**Capability.** An agent that reads tickets sends ``"approval_tickets": true`` in the ``capabilities`` of its tunnel ``auth`` message, next to ``"device_orders": true``. The relay stores it as ``agents.supports_approval_tickets`` and writes it again on every handshake, so a downgrade clears it. ``GET /api/agents`` returns it as ``supports_approval_tickets`` (default ``false``). The relay controls this value, and that gives it no access: only the agent decides whether a ticket is valid. When the relay hides the capability for an agent that is up to date, the approving device sends an add order, as for an older agent. When the relay shows the capability for an older agent, that agent ignores the ticket and answers ``device_not_enrolled`` (see step 7 of **New device**).

**Approval code.** The new device shows it as a QR and as text that the user can copy.

```text
MOBAE|{link_id}|{exp_unix}|{device_key}|{link_secret}|{device_id}|{platform}|{name}|{caps}
```

| Field | Rule |
|-------|------|
| ``link_id`` | 32 lowercase hex characters, from the relay. |
| ``exp_unix`` | When the link expires, from the relay. ASCII decimal digits with an optional leading ``-``, and a value that fits a signed 64-bit integer. No ``+``, no leading zero, and no ``-0``. |
| ``device_key`` | The public key of the new device, 64 lowercase hex characters. |
| ``link_secret`` | 32 random bytes that the new device made for this code, 64 lowercase hex characters. It stays in the memory of the new device. |
| ``device_id`` | The relay device ID of the new device, in the form of the open request. A client reads it in lower case. |
| ``platform`` | ``android``, ``ios`` or ``web``. |
| ``name`` | base64url of the UTF-8 device name, with no padding. The name follows the rule of the [device hello](#secure-channel-device-hello). |
| ``caps`` | What the new device can read: 1 to 8 names with ``,`` between them. A name has 1 to 16 characters from ``[a-z0-9_]`` and occurs once. The name ``ticket`` means that the device reads approval tickets. A client ignores a name that it does not know. |

* The text has exactly nine fields. A client refuses a text that breaks a rule. ``tests/protocol_fixtures/secure_channel/device_link.json`` pins the parse rules.
* **Code without caps.** A client from before approval tickets shows ``MOBAD|…`` with the same first eight fields and no ``caps``. That text has exactly eight fields. A phone reads both texts. A ``MOBAD`` code is a code with no caps, so its device gets no ticket. Each client of this version shows ``MOBAE`` with the name ``ticket``. The approving device reads the caps from the code in hand, not from the relay.
* The code holds a secret. No component writes it to a log or sends it to a server.
* A phone app accepts an approval code in its paste box for a pairing code.

**Relay routes.** Each route needs the signed-in user, with the same token as ``GET /api/devices``. The relay keeps the links in memory only, so a relay restart ends them.

| Route | Caller | Body | Answer |
|-------|--------|------|--------|
| ``POST /api/device-links`` | New device | None | ``201`` ``{"link_id": "<32 hex>", "expires_at": <unix seconds>}`` |
| ``GET /api/device-links/{link_id}`` | New device | None | ``200`` ``{"status": "waiting"}``, or ``{"status": "ready", "sealed": "<base64url>"}`` |
| ``PUT /api/device-links/{link_id}`` | Approving device | ``{"sealed": "<base64url>"}`` | ``204`` |
| ``DELETE /api/device-links/{link_id}`` | New device | None | ``204``, also for an unknown link |

* A link lives 10 minutes from its start.
* A link belongs to the account that made it. For another account, and for an unknown or expired link, the answer is ``404`` ``{"detail": "link_not_found"}``.
* A link takes one sealed value. A second ``PUT`` gets ``409`` ``{"detail": "link_used"}``.
* ``sealed`` has 1 to 131,072 characters of base64url with no padding. Another value gets ``422``.
* An account has at most 5 links at one time, waiting or ready. One more gets ``429`` ``{"detail": "too_many_links"}``.
* The relay never writes a sealed value to a log.

**Sealed agent keys.** The approving device seals one JSON object with AES-256-GCM:

| Part | Value |
|------|-------|
| Key | The 32 bytes of the link secret. One link secret seals one value only. |
| Nonce | 12 random bytes. |
| Associated data | ASCII ``MobaideDeviceLink`` (17 bytes), the byte ``0x01``, the 32 ASCII characters of ``link_id``, and the 32 bytes of ``device_key``. |
| ``sealed`` | base64url with no padding of the nonce, then the ciphertext with its 16-byte tag. |

The plaintext is one UTF-8 JSON object of at most 65,536 bytes:

| Field | Type | Rule |
|-------|------|------|
| ``approved_by`` | object | ``name`` and ``platform`` of the approving device, under the rules of the device hello. |
| ``agents`` | array | 0 to 64 objects. Each has ``agent_id`` (the agent ID rule), ``agent_key`` (64 lowercase hex characters) and ``order`` (``ticket``, ``sent`` or ``queued``). An object with the order ``ticket`` also has ``ticket``: the [approval ticket](#secure-channel-approval-ticket) for that agent, 1 to 1,024 characters of base64url with no padding. With another order, the new device ignores ``ticket``. An ``agent_id`` occurs once. |

Both sides ignore keys that they do not know. The new device refuses the whole value when it cannot open it or when a rule fails. It then pins nothing and stores no ticket. So a value that the relay made or changed has no effect. The new device cannot check a ticket itself. Only the agent can.

**Approving device.** The device must be enrolled with at least one agent of the account. It cannot be a browser (see [device management](#secure-channel-device-management)).

1. It reads the code from its camera or from its paste box. It refuses a code that breaks a rule, a code whose ``exp_unix`` passed more than 60 seconds ago, and a code with its own device key.
2. It shows the name and the platform of the new device, and asks the user to approve. For the platform ``web`` it first warns: the Mobaide server sends the code of the web client, so a person who controls that server could use the browser to reach the user's computers. The user approves only a browser that they use.
3. It handles each agent of the account that has a pinned key under this account, one time for each agent ID, also when the agent list of the relay names an agent twice. The first rule that fits decides:
   * **Not usable.** The open result of the agent already says that this device cannot use it: removed, key changed, or its own approval on the way (a queued order, or a ticket of its own that the agent did not take yet). The device makes no ticket and sends no order, and it removes such an order from the queue when the order attempt shows it. It reports that agent as not approved and leaves it out of the sealed value.
   * **Ticket.** The code has the cap ``ticket``, and the list entry of the agent has ``supports_approval_tickets: true``. The device makes a ticket from the values of the code and ``ordered_at``, and marks the agent ``ticket``. It sends no add order and puts nothing in the [order queue](#secure-channel-order-queue). The agent can be offline.
   * **Add order.** The list entry of the agent has ``supports_device_orders: true``. The device sends an add order with the values of the code and ``ordered_at``. When the agent is offline, or the order gets no answer, it keeps the order (see [order queue](#secure-channel-order-queue)) and marks the agent ``queued``. An order that gets ``200`` or ``201`` marks the agent ``sent``. An order that gets any other answer leaves the agent out of the sealed value.
   * **Neither.** The device sends and queues nothing (see [capability](#secure-channel-device-management)). It reports that agent as not approved with "Update Mobaide on this computer" and leaves it out of the sealed value.
4. It seals the agents with their pinned keys and their tickets, and sends the value with ``PUT``.
5. It shows the result for each computer: approved, waiting until the computer is online (a queued order), or not approved with the reason. For a ticket it shows "Approved. The device connects when this computer is online." and does not say that Mobaide must stay on this device. It names each computer of the account that can use the secure channel and that it has no pinned key for as not included.

**New device.**

1. It needs its device key. When it cannot read its key store, it offers no approval.
2. It starts a link, makes the link secret, and shows the code. It asks for the link every 2 seconds until it is ready, the user cancels, or the answer is ``404`` (the code expired).
3. It opens the value and checks every rule.
4. For each agent, it compares the key with the pin of the signed-in account. Pins of other accounts on this device do not count. With no pin, it pins the key at once: the key came from an enrolled device, so the open result ``ok`` is not needed first. With the same key, nothing changes. With a different key, it asks the user first, as for a pairing.
5. It stores the ticket of each agent whose key is now pinned, with the name of the approving device and the time. It stores no ticket for an agent whose different key the user did not accept. It follows the rules of [Secure channel approval ticket](#secure-channel-approval-ticket) for each stored ticket.
6. It deletes the link.
7. While the device holds a ticket for an agent, it shows "Approved by <name of the approving device>. Connecting…" when the computer is online, and "Approved by <name of the approving device>. Waiting for this computer to come online" when it is not. It does not say that Mobaide must stay on the approving device. The open result ``device_not_enrolled`` then means that the agent cannot read tickets (an older version). The device keeps the ticket and shows "Update Mobaide on this computer", and also offers the code from ``mobaide-agent devices add`` at the computer.
8. For an agent with the order ``queued``, the open result ``device_not_enrolled`` means that the order has not reached the computer yet. Until the first open result ``ok`` from that agent, the device shows "Waiting for the approval to reach this computer" with the name of the approving device, and not "This device was removed from this computer".

### Secure channel approval ticket

Introduced: 2026-12-13, no version change. A ticket is the approval of one new device for one agent, in a form that the new device carries to the agent. The agent trusts an add order because of the channel that it arrives on. A ticket has its own proof, so any connection of the new device can deliver it, at any later time.

Device keys and agent keys are X25519 keys, so there is no signature. The proof is a tag with a key that only the approving device and the agent can compute:

| Part | Value |
|------|-------|
| Shared secret | X25519 of the private key of the approving device and the agent public key. The agent gets the same value from its private key and the approver key. An all-zero result is refused. |
| Ticket key | HKDF-SHA256 (RFC 5869) of the shared secret, with an empty salt, the info ASCII ``MobaideApprovalTicket``, and 32 bytes of output. |
| Cipher | AES-256-GCM with a 16-byte tag. |
| Nonce | 12 random bytes, new for each ticket. |
| Associated data | ASCII ``MobaideApprovalTicket`` (21 bytes), the byte ``0x01``, one byte with the length of the agent ID, the agent ID as UTF-8, the 32 bytes of the approver key, and the 32 bytes of the key of the new device. |
| Plaintext | One UTF-8 JSON object: ``{"v":1,"platform":"web","device_id":"<relay device ID>","ordered_at":<unix seconds>}``. ``platform``, ``device_id`` (in lower case) and ``ordered_at`` have the rules of the [add order](#secure-channel-device-management). |
| Ticket | base64url with no padding of: the byte ``0x01`` (the ticket version), the 32 bytes of the approver key, the nonce, and the ciphertext with its tag. About 210 characters, and at most 1,024. |

What this gives:

* **Authentic.** Only the holder of the approver private key or of the agent private key can make the tag. The agent is the only side that checks a ticket, so this is as strong as a signature here. The relay and the new device cannot make or change a ticket.
* **Bound to the new device.** The key of the new device is in the associated data. The agent takes that key from handshake message 1, which the device proved with its private key. So a ticket that another device presents does not open.
* **Bound to one agent.** The agent ID is in the associated data, and the shared secret belongs to one agent key. A ticket for one computer does not open at another. After ``mobaide-agent key replace``, no older ticket opens.
* **Bound to what the user saw.** The platform is in the ticket, and the hello must say the same platform. The name is not in the ticket. The agent takes it from the hello, as at pairing.
* **No state on the agent.** The agent keeps nothing for a ticket. A ticket that arrives again after the enrolment changes nothing: the device is on the list, and the agent does not read the ticket. After a removal, the removal record refuses it.

**Agent checks.** The agent reads ``approval_ticket`` of an open request only on a ``requests`` connection, and only when the device key is not on the device list and the request has no pairing secret. It then runs these checks in order. The first one that fails decides the answer.

| Step | Check | Fails with |
|------|-------|------------|
| 1 | The ticket is a string of 1 to 1,024 characters of base64url with no padding. It decodes to at least 61 bytes, and its first byte is ``0x01``. | ``ticket_invalid`` |
| 2 | The approver key is on the device list. | ``approver_not_enrolled`` |
| 3 | The record of the approver has a platform other than ``web``. | ``approver_is_browser`` |
| 4 | The ticket opens with the ticket key and the associated data. The agent reads the plaintext only after this step. | ``ticket_invalid`` |
| 5 | The plaintext is a JSON object. ``v`` is ``1``. ``platform`` is the platform of the hello. ``device_id`` is the device ID of the open request. ``ordered_at`` is an integer. | ``ticket_invalid`` |
| 6 | ``ordered_at`` is at most 30 days before and at most 1 day after the clock of the agent. | ``order_out_of_date`` |
| 7 | No [removal record](#secure-channel-device-management) of the device key or of the device ID has a time at or after ``ordered_at``. | ``device_removed_later`` |
| 8 | ``platform`` is not ``web``, or the agent accepts browsers. | Open result ``browsers_refused``, close code ``4024`` |

After the last check the agent enrols the device: ``added_by`` is ``approval``, ``approved_by`` is the approver key, and the name comes from the hello. It writes the audit log line of an add order, with the key prefix of the approver and of the new device, and sends the [device list notice](#secure-channel-device-management).

* A failure of step 1 to 7 gives the open result ``{"ok": false, "error": "approval_refused", "reason": "<the code of the step>"}`` and the close code ``4023``. A client treats a reason that it does not know as ``ticket_invalid``.
* A removed approver cannot leave working tickets behind (step 2). A browser cannot approve (step 3), for the same reason as ``browsers_cannot_approve`` of the add order.
* A full device list gives ``open_refused``, as at pairing. The ticket stays valid.
* The ticket costs the agent one X25519, one HKDF and one AES-GCM step, inside a handshake that the device already paid for. The limit of 64 waiting connections bounds this work.
* The agent does not show or log a ticket.

**Approving device.** It makes one ticket for each agent (see step 3 of [Secure channel device approval](#secure-channel-device-approval)), with a new nonce each time. ``ordered_at`` is the time when the user approved. It keeps no copy of a ticket. A browser makes no ticket.

**New device.**

* It stores each ticket next to the pin of its agent, in the same protected store, for the signed-in account. It never writes a ticket to a log and never sends it to the relay outside a secure channel.
* While it holds a ticket for an agent, each open request of its ``requests`` connection to that agent has ``approval_ticket``. It opens that connection before any other connection to the agent, and it can open it only for the ticket when the agent list shows that the agent is online.
* It deletes the ticket after the first open result ``ok`` of such a connection, after the open result ``approval_refused``, 30 days after it stored the ticket, when the pin of the agent changes or goes away, and at the sign-out that deletes the keys.
* It keeps the ticket after every other open result (``browsers_refused``, ``open_refused``, ``device_not_enrolled``), after a failed handshake, and after any close code. A close code alone never deletes a ticket.
* The reasons in plain words: ``approver_not_enrolled`` "The device that approved this one is no longer on this computer's list." ``approver_is_browser`` "A browser cannot approve a device." ``order_out_of_date`` "The approval is too old." ``device_removed_later`` "This device was removed from this computer after the approval." ``ticket_invalid`` and unknown reasons "This computer did not accept the approval."

### Secure channel order queue

A client keeps each order that did not reach its agent, and sends it later.

* The queue is stored on the device, one for each account. An entry holds the agent ID, the order path, the body, the request ID, the time it was made, and the name of the device that the order adds or removes (for the list below; the name stays on the device and is not sent). An older entry without a name shows "a device". The queue holds at most 200 entries. When it is full, the client keeps no new entry and tells the user that the order was not saved. An entry older than 30 days goes away.
* Add orders and remove orders go into the queue, also a remove from the device list of a computer. A change of the browser setting does not: when it fails, the switch goes back and the client says why. An order for an agent whose list entry has ``supports_device_orders: false`` does not go into the queue. An approval with an [approval ticket](#secure-channel-approval-ticket) sends no order, so it puts nothing in the queue.
* When a ``requests`` connection to an agent opens, the client sends the entries for that agent in order, each with its stored request ID. When the agent list shows that the agent is online and the queue has entries for it, the client can open that connection for them.
* An entry goes away only after an answer from the agent, inside the secure channel, with ``2xx``, ``400``, ``403``, ``404`` or ``409``. Any other answer (for example ``401``, ``429``, ``503``, ``504``) keeps it. A close code, an open result, and an error that the client makes itself count as no answer, and no answer keeps it too.
* **Account device removal.** When the user removes a device from the account, the client also sends a remove order with that ``device_id`` to each agent with a pinned key under this account. An agent that is offline gets it from the queue. An agent whose list entry has ``supports_device_orders: false`` gets no order, and its result tells the user to update Mobaide on that computer. The client shows the result for each computer. The relay supplies the device ID and the online state, so this path depends on the relay. The device list of each computer, and ``mobaide-agent devices remove`` at the computer, do not. A computer of the account that can use the secure channel, and that this device has no pinned key for, gets no order. The client shows that computer in the result as not removed, with the two ways to remove the device there. The result says that the computers removed the device only when each one did.
* **Waiting orders.** While the queue of the account has entries, the account devices screen lists them under "Waiting orders": one row for each entry, with what ("Remove <device>" or "Approve <device>"), which computer, and since when, and the note that this device sends it when the computer is online and Mobaide is open here. A row leaves when its entry leaves the queue.
* **Sign-out.** An explicit sign-out deletes the queue with the keys. When the queue has entries, the sign-out question names their count, says that they are lost, and names the other ways: the device list of that computer from another phone, or ``mobaide-agent devices remove`` at the computer.
* **Where the queue lives.** The queue is only on the device that made the order. Where an order waits, the client says that this device sends it when the computer is online, so Mobaide must stay on this device. The new device of a queued approval names the approving device in the same way, and also offers the code from ``mobaide-agent devices add`` at the computer. A ticket does not wait in a queue: the new device holds it, and no client says that Mobaide must stay on the approving device.

### Secure channel strict mode

Introduced: 2026-12-09, no version change. Strict mode is off by default. The user turns it on for one agent, at the computer or from an enrolled device. An agent in strict mode serves only the secure connections of enrolled devices. So a relay that sends its own requests reaches nothing on that computer.

**The setting.** The key ``mode`` in ``<prefix>/secure_channel/settings.json`` is ``compatible`` (the default) or ``strict``. A file that cannot be read counts as ``strict``. Only these two things change the value:

* The command at the computer: ``mobaide-agent mode strict`` or ``mobaide-agent mode compatible``. ``mobaide-agent mode`` shows the value. Before it turns strict mode on while no device is enrolled, the command asks for a confirmation (or takes ``--yes``), because no device can then reach the computer. While browsers are allowed, it also offers to refuse them (see **Browsers** below). The answer is yes unless the user says no: ``--yes`` and a run outside a terminal take it, and ``--keep-browsers`` keeps browsers allowed.
* An order from an enrolled device: ``PUT /api/secure/settings`` with ``"strict_mode": true`` or ``false``, and ``"refuse_browsers": true`` in the same body when the user also refuses browsers (see [Secure channel device management](#secure-channel-device-management)).

The running agent applies a change within a few seconds, also when the command at the computer made it in another process.

**What the agent refuses.** In strict mode the agent takes nothing from the relay that is not a record of a secure channel:

| From the relay | The agent in strict mode |
|----------------|--------------------------|
| ``proxy_request`` (the HTTP proxy route ``/proxy/{agent_id}/…``) | Runs nothing. Answers ``403`` with ``{"detail": "secure_channel_required"}``. |
| ``create_session`` and ``stop_session`` (legacy control messages) | Runs nothing. Answers ``session_create_failed`` or ``session_stop_failed`` with the error ``secure_channel_required``. |
| ``mobile_session_attach``, ``request_events_snapshot`` | Sends nothing. |
| ``open_autoscan`` | Answers ``close_autoscan`` with the reason ``secure_channel_required``. |
| Session input on ``CH_SESSION_IO``, Auto Scan input on ``CH_AUTOSCAN`` | Drops it. |
| ``plaintext_streams`` | Ignores the counts. The agent sends no session output, session list or event outside a secure channel. |
| ``resolved_command`` and ``resolved_name`` | Never reach a session create, because no plaintext path runs. |

* The agent drops every other control message of the relay before a handler runs, unless it is one of ``ping``, ``secure_open``, ``secure_close``, ``close_autoscan``, ``mobile_session_detach``, ``agent_manifest_update`` and ``agent_uninstall``. So a message type that a later version adds is refused in strict mode until this section allows it.
* The secure connections do not change. The agent accepts the open request of an enrolled device, of a device that brings a valid pairing secret from a code that this computer showed, and of a device that brings a valid [approval ticket](#secure-channel-approval-ticket) of an enrolled phone.
* The device-code pairing at the computer (``mobaide-agent pair --code``) stays refused (decision D10).
* The update notice, the credential push at pairing, ``ping`` and ``agent_uninstall`` do not change in this step.
* The agent sends only the wake notice of each alert (see [Secure channel alerts](#secure-channel-alerts)).
* The agent's local HTTP port on ``127.0.0.1`` does not change. Programs on the computer use it, and the relay cannot reach it.

**The relay.** The agent tells the relay its mode, so that a client gets a clear answer and does not wait in silence:

* While the agent is in strict mode, the ``capabilities`` of its tunnel ``auth`` message hold ``"strict_mode": true``.
* After each change, the agent sends the ``CH_CONTROL`` message ``{"type": "secure_mode", "strict": true}`` (or ``false``).
* The relay stores the mode as ``agents.strict_mode``. It writes it at each handshake (from the capability, so an agent without it counts as ``false``) and when the tunnel ends. A ``secure_mode`` message changes the mode of the live tunnel only. ``GET /api/agents`` returns it as ``strict_mode`` (default ``false``): the mode of the live tunnel for an online agent, and the stored mode for an offline agent. The ``agent.status_changed`` event with ``online: true`` carries it as ``strict_mode``. The relay sends that event again after each ``secure_mode`` message that changes the mode, so the clients follow a change within a few seconds.
* While the agent is in strict mode, the relay closes each plaintext WebSocket of that agent (the routes ``/relay/ws/session/…``, ``/relay/ws/sessions/…``, ``/relay/ws/events/…`` and ``/relay/ws/autoscan/…``) with ``4026`` and the reason ``secure_channel_required``. It answers each request on ``/proxy/{agent_id}/…`` with ``403`` and ``{"detail": "secure_channel_required"}``, and forwards nothing. It does not count these attempts as plaintext use.

These answers of the relay are only hints. The agent refuses by itself in each case.

**Clients.**

* **A device that is not enrolled.** A device without a pinned key for the agent that gets ``4026`` on a plaintext connection, or ``403`` ``secure_channel_required`` from the proxy route, shows "This computer accepts only encrypted devices" with two ways in: approve this device from an enrolled phone, or scan a code from ``mobaide-agent devices add`` at the computer. It tries a plaintext connection to that agent again at most once in 30 seconds.
* **The list hint.** A device without a pinned key for an agent whose entry in the agent list has ``strict_mode: true`` shows the same text at once, online or offline, and opens no plaintext connection to that agent while the value stays ``true``. The value is a hint of the relay: it selects text and can hold back a plaintext try. It never opens a route, and a device with a pin ignores it. With ``false`` or no value (a relay from before this field), ``4026`` and ``403`` still decide. When the value goes from ``true`` to ``false``, the agent left strict mode: the device forgets its refusals of that agent, so the next plaintext try does not wait out the 30 seconds.
* **The switch.** An enrolled device shows the setting on the device list of the computer when the answer of ``GET /api/secure/devices`` has the key ``strict_mode``. An older agent does not send the key, and the client then shows no switch.
* **The warning.** Before the client turns strict mode on, it lists the devices of the account (``GET /api/devices``) whose ``device_id`` is not on the device list of the computer. It says that these devices lose access to this computer until they are enrolled, and that apps from before the secure channel cannot reach it. The user confirms. With no such device, the client still asks for a confirmation. While the agent allows browsers, the same question offers to refuse them too, and this choice starts on. A browser says that it then loses its own access. When the user keeps the choice, the client sends ``"refuse_browsers": true`` and ``"strict_mode": true`` in one order.
* **Turning it off.** Before a phone turns strict mode off, it asks first. It says that the computer then accepts connections that are not encrypted again, and that the Mobaide server can read them and send its own requests.
* **No phone on the list.** When a browser asks the question and the device list of the computer has no phone, the choice to refuse browsers starts off, and the browser warns that with browsers refused no device can reach the computer until a code from ``mobaide-agent devices add``.
* **A failed order.** When the order fails, the switch goes back, and the client says why.
* **Browsers.** A browser can turn strict mode on but not off. The agent answers an order that turns it off from a device whose record has the platform ``web`` with ``403`` and ``{"detail": "browsers_cannot_weaken"}``. The operator serves the code of the web client, and a weaker mode would outlive the browser setting. This rule and the rule for add orders are defence in depth only: an enrolled browser can start sessions on the computer, so it can reach everything that the computer can. The web client shows the switch as on and says how to turn it off: from an enrolled phone, or with ``mobaide-agent mode compatible`` at the computer.

### Secure channel alerts

Introduced: 2026-12-09, no version change. An alert tells a device that a session needs the user. In strict mode no alert content leaves the computer outside a secure channel.

* **The full alert.** It is the ``session.attention`` event on the agent's events stream, with the whole session row: title, workspace, kind and request. A device reads it on its secure ``events`` connection. This does not change.
* **The wake notice.** The agent also sends the relay the ``CH_CONTROL`` message ``user_event`` with the kind ``session.attention``. In strict mode its payload holds only these fields:

| Field | Rule |
|-------|------|
| ``session_id`` | The session. |
| ``reason`` | The attention reason. |
| ``request_id``, ``request_tool_kind`` | Only for ``awaiting_permission`` with a request that a notification can answer (see [Delta 2026-11-27: answer a chat permission from the notification](#delta-2026-11-27-answer-a-chat-permission-from-the-notification)). The ID is random, and the tool kind is a category. Neither holds the text of the request. |

* **The plaintext copy.** In compatible mode the agent adds ``title``, ``project_name``, ``exit_reason``, ``kind`` and ``kind_label`` for apps from before this step, as before. Stage 5 removes the copy.
* **The relay.** It builds the push text from ``reason`` and ``request_tool_kind`` only, with the table below, also when the payload holds a title. The account-wide ``session.attention`` event holds the wake notice fields and ``agent_id``, and the fields of the plaintext copy only when the agent sent them. The relay writes none of these values to its log.

| ``reason`` | Title | Body |
|------------|-------|------|
| ``awaiting_permission`` | ``Permission needed`` | ``A session wants to run a command`` and the other phrases of the tool kinds (Delta 2026-11-27). With no known tool kind: ``A session is waiting for your approval``. |
| ``awaiting_os_permission`` | ``Action needed on your Mac`` | ``A session is paused — your Mac is asking to allow file access. Approve it on the Mac to continue.`` |
| ``turn_finished`` | ``Your move`` | ``A session finished its turn — tap to continue`` |
| ``turn_failed`` | ``Turn failed`` | ``A session hit an error — tap to see what happened`` |
| ``ended`` | ``Session ended`` | ``A session ended`` |

Another reason gives no push. The push keeps ``session_id``, ``agent_id``, the collapse key and the ``CHAT_PERMISSION`` category, as before. It also carries ``reason``, and for a permission alert ``request_tool_kind`` when it is one of the known tool kinds, and ``"mutable-content": 1`` in ``aps``. These values hold no text of the session: the text of the table already shows them.

* **Clients.** A client takes the title, the workspace and the request of an alert only from the agent: from the session row that its agent connection carries (the ``session.attention`` and ``session.updated`` events, and the session list). It never takes them from the account-wide event or from a push. When it has no row for the session, it shows the text of the table.
* Android posts alerts from the events connection of its foreground service, as before.
* iOS posts local alerts from its events connection, as before. While the app does not run, a Notification Service Extension replaces the text of the push with the title, workspace and kind of the session from a cache on the phone, and sets the computer name as the subtitle when the account has more than one computer. The app writes the cache from the session rows of its agent connections and from the agent list. The cache holds no request text, is readable after the first unlock only, and an explicit sign-out and an account deletion delete it. For a session that is not in the cache, or on any error, the push shows the text of the table (decision D9). Nothing new leaves the computer or the phone.
* The web client gets the account-wide event and reads the row of that session from its connection to the agent. For an agent that the tab has no connection to, it shows the text of the table.

### Custom agent types on the agent

Introduced: 2026-12-09, no version change. Each agent keeps its own custom agent types and finds the launch command itself. The agent's own list wins over a command that the relay adds, and on the request channel and in strict mode no command of the relay reaches a session create. So a custom agent type starts on the request channel and in strict mode.

**Capability.** The ``capabilities`` of ``GET /api/version`` hold ``"custom_agent_types": {"local": true}``, and the ``capabilities`` of the tunnel ``auth`` message hold ``"custom_agent_types": true``. A client uses the list of the agent only for an agent with this capability. For another agent it uses the account list of the relay ([Custom-type REST registry](#custom-type-rest-registry)), as before.

**Storage.** The agent keeps the types in ``custom_agent_types.json``, next to ``projects.json``, in a file that only the owner can read. An update and a reinstall keep it. An uninstall deletes it. The types of one computer do not sync to another computer.

**Routes.** They exist on the request channel, on the proxy route in compatible mode, and on the agent's local port.

| Route | Body | Answer |
|-------|------|--------|
| ``GET /api/custom-agent-types`` | None | ``200`` ``{"types": [<type>, …]}``. The types are in the order of ``created_at``, then ``id``. |
| ``POST /api/custom-agent-types`` | ``{"name", "command"}`` | ``201`` ``<type>``. |
| ``PATCH /api/custom-agent-types/{id}`` | ``{"name"?, "command"?}`` | ``200`` ``<type>``. At least one field. |
| ``DELETE /api/custom-agent-types/{id}`` | None | ``204``. |

* ``<type>`` is ``{"id", "name", "command", "created_at", "updated_at"}``, the row shape of the account list. ``id`` has 12 lowercase hex characters, and the session kind of the type is ``custom_<id>``. The times are ISO 8601, UTC.
* The rules are those of the account list: ``name`` has 1 to 60 characters after trimming, and is unique on the computer with ASCII case folding. ``command`` has 1 to 1000 characters after trimming. No field holds a NUL character. A computer has at most 20 types.
* Errors: ``404`` ``{"detail": "Custom agent type not found"}`` for an unknown ID; ``409`` for the limit or a name that is taken, each with its own ``detail``; ``422`` for a body that breaks a rule, an empty ``PATCH`` body and a blank field.

**No import.** The types of the account list do not move to the agent. The relay stored their commands, so they are not trusted on the computer. The user adds a type again on each computer that has the capability. The new type gets a new ID, so the saved shortcuts of the old kind do not apply to it.

**Event.** After each change the agent sends ``custom_agent_types.changed`` on its events stream, with the payload of ``GET /api/custom-agent-types``. The snapshot of a new events connection holds this event too.

**Session create.** For ``cli: "custom_<id>"`` (``POST /api/sessions`` on every path, and the legacy ``create_session`` message), the agent takes the command and the name (``kind_label``) from its own list.

* The agent uses its own list first. So a command that the relay adds to a session create cannot replace the command of a type that the computer has. In compatible mode the relay can still send its own requests, including changes to the list (see the limits of [compatible mode](#secure-channel-in-compatible-mode)). Strict mode does not undo such changes.
* When its list has no such ID, a ``resolved_command`` that the relay added still starts the session, but only on a plaintext path in compatible mode. This serves apps from before this step.
* Else the answer is ``404`` ``{"detail": "Custom agent type not found"}``, or ``session_create_failed`` on the control path.
* The request channel removes ``resolved_command`` and ``resolved_name`` from every body, as before.

**Relay.** On the proxy route, the relay adds the command of its account list to a session create with a custom ``cli``, as before. When its list has no such ID and the live tunnel sent the capability ``custom_agent_types``, it forwards the request without ``resolved_*`` fields, and the agent answers.

**Clients.**

* A client reads the types of a computer from its agent, and creates, edits and deletes them there. The editor says that the type belongs to this computer. The list follows ``custom_agent_types.changed``.
* The account list and the ``custom_type.*`` user events still serve agents without the capability.
* When the user deletes a type on an agent, the client keeps the saved shortcuts of that kind, because another computer can have a type with the same ID.
* A ``404`` "Custom agent type not found" from a session create means that the type is gone: the client says so and reads the list again.

### Secure channel rollout counts

The relay counts device connections for the release gates. It records no content.

* The ``monitoring.sample`` log line has ``channel_connections``: counts since the relay started, with keys of the form ``{secure|plaintext}|{agent version}|{android|ios|web|unknown}``.
* The device registry has ``last_secure_at`` and ``last_plaintext_at`` for each device. The relay writes each value at most once in 10 minutes. A plaintext proxy request also sets ``last_plaintext_at``.
* The ``monitoring.sample`` log line also has ``secure_closes``: secure connections that ended with a code from 4020 to 4027, since the relay started, with keys of the form ``{code}|{android|ios|web|unknown}``. The code is the one that ended the connection: a close that the relay ordered (its own, or the agent's ``secure_close``), else the close frame of the device.
* The table ``secure_channel_daily`` counts, for each device and UTC day, the secure connections that opened (event ``opened``) and the ends with each of these codes (event ``close_{code}``). A handshake failure is an end with 4020. The relay writes the counts once a minute, and a restart loses at most that minute. It deletes rows after 35 days, and the rows of a device that is no longer in the registry.
* ``deploy/prod/secure_channel_gate.py`` reads these values and prints the numbers of gate G2. It only reads.

### Delta 2026-12-04: line clear on submit

No version change: the frame layout and the bytes the apps send stay the same. Only the agent changes.

Android and iOS put ``0x01 0x0B`` (Ctrl+A, Ctrl+K) at the start of every submit (``m``) payload, to clear the input line before the text. Readline, zle and the CLI TUIs read them as "go to the start of the line, delete to the end". A program without such keys took them as text: cmd.exe ran every message as the command ``^A``. The agent now sends the two bytes only where they work:

| Who reads the line | What the agent sends in their place |
|---|---|
| A Linux or macOS terminal in canonical mode (``ICANON`` on: dash, ``read``, a password prompt) | The terminal's kill character (``VKILL``, normally Ctrl+U) |
| cmd.exe at its own prompt (a Windows terminal session whose cmd.exe has no child process) | Esc |
| A program that such a cmd.exe runs (PowerShell, Python, ssh, …) | Nothing: the two bytes are dropped, because Esc can mean something else there |
| Anything else (readline, zle, the CLI TUIs, custom agent commands) | ``0x01 0x0B``, as before |

* A replacement goes out as its own PTY write, and the agent waits 0.2 s (``LINE_CLEAR_DELAY_SECONDS``) before the rest of the payload. ConPTY reads Esc as the Esc key only when it arrives alone.
* The web client has no command field and sends no ``m`` frame.
* An older agent passes the two bytes on: with it, cmd.exe still runs ``^A``.

### Delta 2026-12-10: agent tunnel read deadline

No version change. Only the agent changes.

* The relay sends the agent the ``CH_CONTROL`` message ``{"type": "ping"}`` every ``WS_PING_INTERVAL`` seconds (20 by default). This value must stay at 30 or less.
* After ``auth_ok``, the agent aborts a tunnel that brings no data for 90 seconds (``RELAY_READ_TIMEOUT``, ``0`` turns the check off), and dials again with its usual backoff. Data counts when it arrives on the socket, not when the agent's reader takes it, so a slow handler alone does not trip the deadline. Before, a path that dropped packets without a reset kept the computer offline until TCP gave up, many minutes later.
* The agent aborts the connection and does not send a close frame, because a close first waits for the send buffer, which does not drain on a dead path.
* An older agent waits for TCP, as before.

### Delta 2026-12-13: agent order in the sessions tree

No version change: one additive ``central_server`` REST route and one additive user-event kind. The agent is untouched.

The sessions panel and the Sessions screen let the user drag agents and workspaces into an order. The workspace order is the agent's own, saved with the existing ``PATCH /api/projects/order`` (Delta 2026-11-04). The agent order is per account:

| Route | Body | Result and notes |
|-------|------|------------------|
| ``PUT /api/agents/order`` | ``{"agent_ids": [str]}`` | The account's agents (``AgentSummary``), in the new order. |

* Dashboard/user JWT, non-admin.
* Each ID matches ``^[A-Za-z0-9_-]{1,64}# Wire-protocol versions

The Mobaide system uses a single **integer** ``protocol_version`` as the authoritative compatibility signal between the Android app, ``mobaide_agent``, and ``central_server``. The three human-facing semvers (``android-vX.Y.Z``, ``agent-vX.Y.Z``, ``server-vX.Y.Z``) are independent and ship on their own cadence; they do **not** gate compatibility.

**Naming note.** The product calls a named launch folder a **workspace**. The wire and storage names still say "project" for compatibility: the ``/api/projects…`` routes, ``projects.changed``, JSON keys such as ``project_name``, and the agent file ``projects.json``.

On this page:

* [proto-v8 (current)](#proto-v8-current)
* [proto-v7 (superseded by proto-v8)](#proto-v7-superseded-by-proto-v8)
* [proto-v6 (superseded by proto-v7)](#proto-v6-superseded-by-proto-v7)
* [proto-v5 (superseded by proto-v6)](#proto-v5-superseded-by-proto-v6)
* [proto-v4 (superseded by proto-v5)](#proto-v4-superseded-by-proto-v5)
* [proto-v3 (superseded by proto-v4)](#proto-v3-superseded-by-proto-v4)
* [proto-v2 (superseded by proto-v3)](#proto-v2-superseded-by-proto-v3)
* [Application-level WebSocket close codes](#application-level-websocket-close-codes)
* [proto-v1 (superseded by proto-v2)](#proto-v1-superseded-by-proto-v2)
* [How to bump](#how-to-bump)

## proto-v8 (current)

* Specified: 2026-11-30. In use from 2026-12-01, in compatible mode: a device that is enrolled with an agent uses the secure channel for all traffic to that agent, and every other pair of device and agent works as in proto-v7.
* The constants are in [Secure channel version constants](#secure-channel-version-constants).
* Everything in proto-v7 stays valid. proto-v8 adds the secure channel and changes no plaintext message.
* 2026-12-08, no version change: device management with orders from an enrolled device, the browser setting, and device approval (see [Secure channel device management](#secure-channel-device-management)). An older agent answers the new paths with ``404``.
* 2026-12-09, no version change: [strict mode](#secure-channel-strict-mode) as a setting, [alerts](#secure-channel-alerts) whose content stays inside the secure channel in strict mode, and [custom agent types that the agent keeps](#custom-agent-types-on-the-agent).
* This chapter is the contract for the end-to-end **secure channel** between one device and one agent. The relay moves the bytes of a secure channel. It cannot read them and cannot change them.

The agent (Python), Android, iOS and web each have their own implementation of this chapter. All four must pass the shared test vectors (see [Secure channel test vectors](#secure-channel-test-vectors)).

### Secure channel terms

| Term | Meaning |
|------|---------|
| Device | One install of a client: an Android app, an iOS app, or one browser profile. |
| Agent key | The long-term X25519 key pair of one agent. The private part never leaves the computer. |
| Device key | The long-term X25519 key pair of one device, one per signed-in account. The private part never leaves the device. |
| Pinned agent key | The agent public key that a device stored at pairing. The device talks only to this key. |
| Enrolled device | A device whose public key is on the agent's device list. |
| Connection | One WebSocket between a device and the relay, for one purpose. Each connection has its own secure channel and its own keys. |
| Message | One application frame, as the connection carries it today (a binary session frame or a JSON text frame). |
| Record | One encrypted unit on the wire. A message travels in one or more records. |

Keys and secrets are raw 32-byte values. Inside JSON they are lowercase hex strings of 64 characters.

### Secure channel connection order

Every connection runs the same five steps. The device starts.

```text
device                                   agent
  | -- handshake message 1 (device hello) --> |
  | <-- handshake message 2 ----------------- |
  | -- record: open request ----------------> |
  | <-- record: open result ----------------- |
  | <== records: messages, both ways ======> |
```

* One WebSocket **binary** message carries exactly one handshake message or exactly one record. Do not use base64.
* A WebSocket **text** message on a secure connection is never agent data. Only the relay can send one (for example a close reason). A device shows it to nobody and takes no parameter from it.
* A reconnect is a new connection. It runs a new handshake and gets new keys. There is no key change inside a connection.
* Each handshake message must arrive within 10 seconds of the step before. If it does not, the waiting side closes with ``4020``.
* The open request must arrive within 10 seconds of handshake message 2, and the open result within 10 seconds of the open request. If one does not, the waiting side closes with ``4027``.
* The agent lets at most 64 connections wait for an open request at one time. It closes a new connection over that limit with ``4024``.

### Secure channel handshake

The handshake is ``Noise_IK_25519_AESGCM_SHA256`` from the Noise Protocol Framework specification, revision 34 (https://noiseprotocol.org/noise.html). The device is the initiator. The agent is the responder.

```text
<- s
...
-> e, es, s, ss
<- e, ee, se
```

| Part | Choice |
|------|--------|
| Key agreement | X25519 (RFC 7748). An all-zero result fails the handshake. |
| Cipher | AES-256-GCM. The nonce is 4 zero bytes, then the 64-bit Noise counter in big-endian order. The tag has 16 bytes. |
| Hash | SHA-256. Key derivation is the Noise HKDF with HMAC-SHA-256. |
| Pre-message | The device knows the agent public key before the handshake. It takes that key from its pinned store, never from the relay. |

| Message | Direction | Bytes |
|---------|-----------|-------|
| 1 | device → agent | ``e`` (32) + encrypted device public key (32 + 16) + encrypted [device hello](#secure-channel-device-hello) (length + 16). At least 96 bytes. |
| 2 | agent → device | ``e`` (32) + encrypted empty payload (16). Exactly 48 bytes. |

Rules:

* Message 2 carries no payload in channel version 1. A device closes when it finds one.
* After message 2, both sides split the Noise state into two cipher keys: one for device → agent records and one for agent → device records.
* Message 1 alone proves nothing, because the relay can send an old message 1 again. The agent answers it, but it runs nothing, sends nothing more, and changes no state until the [open request](#secure-channel-first-records) of the same connection is valid.
* The agent learns the device public key from message 1. The relay never sees it.
* Write only the handshake logic. X25519, AES-GCM, SHA-256 and HMAC come from the platform library or an audited library.

### Secure channel prologue

Both sides build the prologue from values that they know themselves. The handshake fails when the two prologues differ. So the relay cannot move a connection to a different agent, purpose or session, and cannot force an older channel version.

| Field | Bytes | Value |
|-------|-------|-------|
| Label | 20 | ASCII ``MobaideSecureChannel`` |
| Channel version | 1 | ``0x01`` |
| Purpose | 1 | See the table below |
| Agent ID length | 1 | 1 to 255 |
| Agent ID | 1–255 | UTF-8 |
| Session ID length | 1 | 0 to 255 |
| Session ID | 0–255 | UTF-8. Present only for the purpose ``session_io``. |

| Purpose | Value | Carries | Message type |
|---------|-------|---------|--------------|
| ``session_io`` | ``0x01`` | The I/O of one session (terminal and chat frames) | Binary |
| ``sessions_list`` | ``0x02`` | The session list stream | JSON text |
| ``events`` | ``0x03`` | The agent events stream | JSON text |
| ``autoscan`` | ``0x04`` | One Auto Scan stream | JSON text |
| ``requests`` | ``0x05`` | The [request channel](#secure-channel-request-channel) | JSON text |

The first four values equal the tunnel channel types of ``relay/envelope.py``. JSON text is UTF-8.

The agent takes the purpose and the session ID of a connection from the relay only as a hint for the prologue. A false hint makes the handshake fail.

### Secure channel device hello

The payload of handshake message 1 is one JSON object. It carries no command and no secret.

| Field | Type | Rule |
|-------|------|------|
| ``name`` | string | The device name for the device list. 1 to 100 Unicode code points. No code point of the general categories Cc (control), Cf (format), Cs (surrogate), Zl (line separator) or Zp (paragraph separator). |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |

The encoded object has at most 1024 bytes. The agent ignores other keys. A hello that breaks a rule fails the handshake.

The agent shows the name in a terminal and in prompts at the computer, so the name rule keeps escape sequences and hidden characters out. A client makes the name from any text with these steps, in this order:

1. Remove each code point of the five categories.
2. Remove U+0020 spaces at both ends.
3. Keep the first 100 code points, then remove U+0020 spaces at the end again.
4. If nothing is left, use ``Unknown device``.

### Secure channel records

After the handshake, each side sends only records.

* A record is one Noise transport message: AES-256-GCM with the cipher key of its direction, the Noise counter as the nonce, and empty associated data.
* A record has at most 65,535 bytes, which is the Noise limit. The 16-byte tag is part of that size.
* The counter starts at 0 in each direction and grows by 1 for each record. It is not on the wire. So the receiver accepts records only in strict order: a changed, replayed, dropped or reordered record fails the tag check.
* A record that fails any check closes the connection with ``4021``. The side that found the fault stops using the channel. The device then reconnects with a new handshake.
* The relay must never drop a record of a secure connection. When a queue for such a connection is full, the relay closes the connection with ``4025``.
* A sender puts the records of one message on the wire together and in order. Two senders on one connection must not mix their records.

The plaintext of a record is one kind byte and a body.

| Kind | Value | Body |
|------|-------|------|
| Final | ``0x00`` | The last or only fragment of a message. 0 to 65,518 bytes. |
| More | ``0x01`` | A fragment that is not the last one. Exactly 65,518 bytes. |
| Ping | ``0x02`` | 8 bytes: a count (see [Secure channel liveness](#secure-channel-liveness)). The record carries no message. |

The first record in each direction is a final record: the [open request](#secure-channel-first-records) or the open result. So a side holds at most 65,518 bytes for a connection that is not open yet.

### Secure channel liveness

The relay can hold a record back and deliver it later. Without a limit, it could deliver an old input or an old request at a moment of its choice. So each side confirms, inside the channel, what it received.

* The body of a ping is the number of records that the sender of the ping has received on this connection, as a 64-bit big-endian integer. The number counts every kind of record.
* A count confirms the records that the other side sent before it: a count of ``n`` confirms the first ``n`` records.
* After its first record, each side sends a ping every 30 seconds.
* A side closes the connection with ``4027`` when a record that it sent 90 seconds ago is still not confirmed. It then stops using the channel, so a record that arrives later has no effect.
* A count is never lower than the count before it, and never higher than the number of records that the receiver of the ping has sent. A different count closes the connection with ``4021``.
* A ping can arrive between the fragments of a message. A side also sends a ping when the [flow control](#secure-channel-flow-control) rule asks for one.
* Both sides measure these times with a clock that keeps counting while the computer or the device sleeps, and each side checks the limit at once when it wakes. So a record that the relay held over a sleep has no effect. The agent closes every connection with ``4027`` when it finds that the computer slept.
* Each side also checks the limit before it opens a record. After a wake, a held record can arrive before the wake check runs. A ping that arrives after the limit does not confirm the records that were too old.
* So the relay can delay a record by about 90 seconds at most. It can also cut a connection after any record. A device cannot tell such a cut from a network fault.

### Secure channel flow control

A confirmation travels only in a ping. Without a rule, a long message on a slow link stays unconfirmed past the 90-second limit, and the connection closes again after each reconnect. So each side limits what it has on the wire, and each side confirms early while a lot arrives.

| Name | Value |
|------|-------|
| Window | 524,288 bytes |
| Confirm step | 131,072 bytes |

All sizes are whole records as they are on the wire.

* **Receiver.** When the records that a side received since its last ping total the confirm step or more, it sends a ping at once. It does not wait for the 30-second timer.
* **Sender.** A side does not put a final or a "more" record on the wire while the records that it sent and that are not confirmed total the window or more. It waits for a ping. A ping is never held back, and a side still sends its own pings while it waits.
* A side encrypts each fragment just before the fragment goes out. So a ping can take the next counter between two fragments of a long message.
* The 90-second limit of a record starts when the record goes on the wire, not when its message entered a queue.
* A link that moves less than about 8 KiB each second cannot carry a long message inside the limit. The connection then closes with ``4027``.

### Secure channel fragments

* A message of at most 65,518 bytes travels in one final record.
* A longer message is cut into fragments of 65,518 bytes. Each fragment but the last travels in a "more" record. The last fragment travels in a final record. So each message has exactly one encoding.
* The receiver joins the bodies in order. A final record gives the complete message.
* A message has at most 16,777,216 bytes (16 MiB).
* The receiver closes with ``4021`` for: an empty plaintext, an unknown kind, a "more" record whose body is not full, an empty final record after a "more" record, a message over the limit, a first record that is not a final record, and a ping whose body does not have 8 bytes.

### Secure channel first records

The first message in each direction opens the connection. Both are JSON objects in one final record, for every purpose.

**Open request** (device → agent, the first device message):

| Field | Type | Rule |
|-------|------|------|
| ``device_id`` | string | The relay device ID of this device: 36 characters in the form ``xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`` with hex digits. The agent stores it in the device list. A different form gives ``open_refused``. |
| ``pairing_secret`` | string, optional | The one-time pairing secret, 64 hex characters. Allowed only on a ``requests`` connection, and only when the device enrols at pairing. |
| ``approval_ticket`` | string, optional | An [approval ticket](#secure-channel-approval-ticket) for this agent, 1 to 1,024 characters. The agent reads it only on a ``requests`` connection, and only when the device key is not on the device list. A request never has both a pairing secret and a ticket. |

**Open result** (agent → device, the first agent message):

| Field | Type | Rule |
|-------|------|------|
| ``ok`` | boolean | ``true`` when the agent accepts the connection. |
| ``error`` | string | Present when ``ok`` is ``false``. One of the codes below. |
| ``reason`` | string | Present with the error ``approval_refused``. One of the reasons in [Secure channel approval ticket](#secure-channel-approval-ticket). |

| ``error`` | The agent then closes with | Meaning |
|---------|----------------------------|---------|
| ``device_not_enrolled`` | ``4022`` | The device key is not on the device list, and the request has no pairing secret and no approval ticket that the agent reads. |
| ``pairing_refused`` | ``4023`` | The pairing secret is wrong, used or expired, or it came on a connection that is not a ``requests`` connection. |
| ``approval_refused`` | ``4023`` | The approval ticket is not valid for this device at this agent. ``reason`` says why. |
| ``browsers_refused`` | ``4024`` | The agent refuses browsers, and this device is a browser (see [Secure channel browser setting](#secure-channel-browser-setting)). |
| ``open_refused`` | ``4024``, or ``4020`` when the handshake used an agent key that ``key replace`` replaced since | The open request is not valid (for example, it has a pairing secret and an approval ticket), or the agent cannot serve this connection (for example Auto Scan is not configured, or the device list is full). |

Rules:

* The agent enrols a device and uses up the pairing secret only after the open request with that secret opened correctly. The agent keeps only a hash of the secret.
* The agent enrols a device with an approval ticket only after the open request with that ticket opened correctly and the ticket passed every check. The agent keeps no record of a ticket.
* An agent from before approval tickets does not know ``approval_ticket`` and ignores it. Its answer to a device that is not on the list is ``device_not_enrolled``.
* The agent sends the open result before any other message. After a refusal it sends nothing more and closes.
* A device can send messages directly after the open request. The agent drops them when it refuses the connection.
* The open result arrives inside the channel, so the device can trust it. A close code comes from the relay and is only a hint (see [Secure channel close codes](#secure-channel-close-codes)).
* Both sides ignore keys that they do not know.
* The agent does not show or log the ``device_id`` of an open request that it refused.
* A side that cannot read an open request, an open result, or a later JSON message as JSON closes the connection with ``4021``.

### Secure channel request channel

A ``requests`` connection replaces the HTTP proxy route ``/proxy/{agent_id}/…`` for one agent. It carries the same requests and the same responses, with one exception (see the last rule below). After the first records, each message is one JSON object.

**Request** (device → agent):

| Field | Type | Rule |
|-------|------|------|
| ``request_id`` | string | 1 to 64 characters from ``[A-Za-z0-9._:-]``. The device makes it from at least 128 random bits. |
| ``method`` | string | ``GET``, ``POST``, ``PUT``, ``PATCH`` or ``DELETE``. |
| ``path`` | string | The agent API path, for example ``/api/sessions``. |
| ``query`` | object, optional | The query parameters as strings. |
| ``body`` | any JSON, optional | The request body. |

**Response** (agent → device):

| Field | Type | Rule |
|-------|------|------|
| ``request_id`` | string | The ID of the request. |
| ``status`` | integer | The HTTP status that the proxy route returns today. |
| ``body`` | any JSON, optional | The response body. Absent for ``204``. |

Rules:

* Status codes and error bodies stay as they are on the proxy route.
* Several requests can be open at one time. Responses can arrive in any order.
* **The agent runs a request ID one time only.** It keeps the request IDs of each device key for at least 10 minutes, across connections. For an ID that it has seen, it runs nothing and answers ``409`` with the body ``{"detail": "duplicate_request"}``.
* A device waits 30 seconds for a response, the same limit as the proxy route. After that it reports ``504`` to its caller.
* When the connection closes, the device reports ``503`` for each open request. It can send such a request again with the **same** ``request_id`` on the next connection. A ``409`` ``duplicate_request`` then tells it that the agent ran the request and the response was lost. The device reads the current state again.
* A large body travels as [fragments](#secure-channel-fragments).
* **Exception: custom agent types.** On the proxy route the relay adds ``resolved_command`` and ``resolved_name`` to a session create for a ``custom_<id>`` type. The relay cannot change a request on the request channel, so the agent removes both fields from every request-channel body. An agent with [its own list of custom agent types](#custom-agent-types-on-the-agent) takes the command from that list. An older agent answers such a session create with ``400``.

### Secure channel device list

The agent keeps one record for each enrolled device. The agent's list is the authority: the relay cannot add or remove a record.

| Field | Type | Meaning |
|-------|------|---------|
| ``device_key`` | string | The device public key, 64 hex characters. It identifies the record. |
| ``name`` | string | The name from the device hello of the latest valid open request. The agent writes a new name at once, logs one audit line for the change, and sends ``secure_devices.changed``. So a device that changes how it names itself (for example after an update of the app) shows the new name on each computer after its next connection. |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |
| ``device_id`` | string | The relay device ID from the open request. |
| ``added_at`` | string | When the agent enrolled the device. ISO 8601, UTC. |
| ``added_by`` | string | ``pairing`` (a QR scan or a pairing link at the computer) or ``approval`` (an add order or an [approval ticket](#secure-channel-approval-ticket) from an enrolled device). |
| ``approved_by`` | string or null | For ``approval``, the ``device_key`` of the device that gave the order or made the ticket. Else ``null``. |
| ``last_seen_at`` | string or null | The time of the last valid open request from this device. ISO 8601, UTC. |

When a device is removed from the list, the agent closes every connection of that device key at once. The agent also checks the list again before it runs each request, so a removed device cannot finish work on a connection that the relay keeps open. The file also keeps [removal records](#secure-channel-device-management), so a late add order or an approval ticket from before the removal cannot bring a removed device back.

### Secure channel close codes

These codes are in the application-private range, next to the codes in [Application-level WebSocket close codes](#application-level-websocket-close-codes).

| Code | Name | Who closes | Meaning |
|------|------|------------|---------|
| 4020 | ``SECURE_CHANNEL_HANDSHAKE_FAILED`` | Device or agent | A handshake message has a wrong length, cannot be decrypted, has a hello that is not valid, or did not arrive in time. Causes include a different agent key, a different prologue and a different channel version. Also: the agent closes the connections whose handshake used an agent key that ``key replace`` replaced. |
| 4021 | ``SECURE_CHANNEL_RECORD_INVALID`` | Device or agent | A record failed its tag check, is too long, broke a rule for fragments, pings or the first record, or holds a message that is not valid JSON where JSON is required. |
| 4022 | ``SECURE_CHANNEL_DEVICE_NOT_ENROLLED`` | Agent | Open result ``device_not_enrolled``. |
| 4023 | ``SECURE_CHANNEL_PAIRING_REFUSED`` | Agent | Open result ``pairing_refused`` or ``approval_refused``. |
| 4024 | ``SECURE_CHANNEL_OPEN_REFUSED`` | Agent | Open result ``open_refused``. Also: the agent closed a new connection because too many connections wait for an open request. That case has no open result, and the device tries again later. |
| 4025 | ``SECURE_CHANNEL_QUEUE_FULL`` | Relay or agent | A queue of this secure connection is full. No record is dropped. |
| 4026 | ``SECURE_CHANNEL_REQUIRED`` | Relay | The agent is in [strict mode](#secure-channel-strict-mode) and refuses a connection that is not a secure channel. The relay closes such a plaintext connection for the agent. |
| 4027 | ``SECURE_CHANNEL_TIMEOUT`` | Device or agent | An open request or an open result did not arrive in time, or a record was not confirmed in time (see [Secure channel liveness](#secure-channel-liveness)). |
| 4028 | ``SECURE_CHANNEL_UNAVAILABLE`` | Relay | The agent's tunnel does not serve secure connections (an older agent, or an agent that cannot read its key store). |

The relay also uses ``4012`` (agent offline for a moment) on a secure connection: the agent's tunnel closed or was replaced. The device connects again with a new handshake.

The agent cannot close the device's WebSocket itself. It asks the relay to close it with the code.

A close code is not authenticated: the relay can send any code. So a device follows these rules for every code:

* It never sends plaintext to an agent because of a close code.
* It never deletes or replaces its device key or a pinned agent key because of a close code.
* It shows "this device is not enrolled" as a fact only after an open result said so.

### Secure channel downgrade and pin rules

These rules keep the relay from moving a device back to plaintext or to a different key.

* A device that has a pinned agent key for an agent opens only secure connections to that agent. Nothing that the relay sends changes this: not a close code, not a missing capability, and not an error.
* A device that cannot read its key store opens no connection that is not secure. A key store reports "cannot read" as an error. It does not report it as "no key".
* A device never takes an agent key from the relay.
* A device replaces a pinned agent key only when the user pairs that computer again. A pairing that brings a different key for an agent that is already pinned needs the user's confirmation first.
* A device never makes a new device key in place of one that it cannot read.
* Until an agent is in strict mode, it still accepts proto-v7 connections that are not secure. Only strict mode gives the full protection against a relay that sends its own requests.

### Secure channel limits

The relay still sees the length and the time of each record, and the account, agent, device and session IDs of each connection. It can delay a record within the liveness limit, and it can close a connection at any time.

### Secure channel test vectors

The vectors are in ``tests/protocol_fixtures/secure_channel/``. Every key in them exists only for tests.

| File | Content |
|------|---------|
| ``noise_ik_public.json`` | Published vectors for ``Noise_IK_25519_AESGCM_SHA256`` from two open-source Noise implementations. They prove the pattern. |
| ``handshake.json`` | Mobaide vectors: prologues, complete handshakes with the first records, handshake messages that each side must refuse, and device names before and after the cleaning steps. |
| ``records.json`` | Mobaide vectors: one stream of messages and a ping with their records and fragments, and record sequences that the receiver must refuse. |
| ``device_link.json`` | Mobaide vectors for [device approval](#secure-channel-device-approval): approval codes to encode and to parse, sealed agent keys, and sealed values that the new device must refuse. |
| ``approval_ticket.json`` | Mobaide vectors for the [approval ticket](#secure-channel-approval-ticket): ticket keys, tickets with their open requests, and open requests with the open result that the agent must give. |

The handshake vectors also hold pings with their counts.

``mobaide_agent/tests/secure_channel_vectors.py`` builds the Mobaide files from the Python implementation. An independent Noise implementation checked that output during development. A change to this chapter changes the vectors in the same pull request.

The agent implements both sides of the handshake. A client implements only the device side, so it skips the list ``rejected_message_1``.

Only the agent opens a ticket, so a client skips the list ``agent_cases`` of ``approval_ticket.json``. The fixed nonce of the ticket vectors exists only there: a device makes a new random nonce for each ticket. A browser makes no ticket. The web client checks the form of each ticket and builds each open request.

### Secure channel version constants

Introduced: 2026-12-01.

| Component | Setting |
|-----------|---------|
| Python support: both ``mobaide_agent`` and ``central_server`` | ``PROTOCOL_VERSION = 8``, ``SUPPORTED_PROTOCOL_VERSIONS = (6, 7, 8)``, ``MIN_CLIENT_PROTOCOL_VERSION = 6``, ``SECURE_CHANNEL_MIN_PROTOCOL_VERSION = 8`` |
| Android, iOS, web | ``APP_PROTOCOL_VERSION = 8`` |

* The relay still accepts proto-v6 and proto-v7 agents, and apps from before the secure channel. They use the plaintext paths of proto-v7, which do not change.
* Deploy the relay first, then the agent, then the clients. A proto-v8 agent that meets a relay without proto-v8 is closed with ``4002`` and waits.
* An agent tells the relay that it serves secure connections with ``"secure_channel": true`` in the ``capabilities`` of its tunnel ``auth`` message. The relay opens a secure connection only to a tunnel that negotiated version 8 or higher and sent this capability.
* A client reads ``agent_protocol_version`` from ``GET /api/agents`` as a hint: 8 or higher means "this computer can use the secure channel". The hint only selects the text that the client shows. It never selects plaintext for a paired device (see [Secure channel client rules](#secure-channel-client-rules)).

### Secure channel relay route

A device opens each secure connection on one relay route:

```text
wss://<relay>/relay/ws/secure/{agent_id}/{purpose}?token=<mobile access token>[&session_id=<id>]
```

* ``purpose`` is the name from the purpose table: ``session_io``, ``sessions_list``, ``events``, ``autoscan`` or ``requests``.
* ``session_id`` is present for ``session_io`` only. It has at most 255 bytes.
* The token and the account checks are the same as on the proto-v7 routes ``/relay/ws/…``, with the same close codes (``4001``, ``4003``, ``4010``, ``4012``).
* The relay closes with ``1003`` for an unknown purpose or a wrong ``session_id``, with ``1009`` for a binary message over 65,535 bytes, and with ``4028`` when the agent's tunnel does not serve secure connections.
* The relay ignores a text message from the device.

The relay gives the connection a **connection ID** (32 hex characters). The device never sees it. Between the relay and the agent, every message of the connection travels in a tunnel envelope of the channel type ``0x20`` (``CH_SECURE``). The envelope's session ID field holds the connection ID, and its payload is the WebSocket binary message, unchanged.

Control messages on the tunnel (``CH_CONTROL``, JSON):

| Message | Direction | Fields | Meaning |
|---------|-----------|--------|---------|
| ``secure_open`` | relay → agent | ``connection_id``, ``purpose``, ``session_id`` (for ``session_io``) | A device connection opened. The agent now waits for handshake message 1. The purpose and the session ID are hints for the prologue only. |
| ``secure_close`` | relay → agent | ``connection_id`` | The device connection is gone. |
| ``secure_close`` | agent → relay | ``connection_id``, ``code`` | Close the device connection with this code, after the frames that the agent sent before. The relay accepts ``4020`` to ``4027`` and ``4012``; it uses ``1000`` for any other value. |
| ``plaintext_streams`` | relay → agent | ``events``, ``sessions_list`` (counts), ``sessions`` (session ID → count) | How many plaintext clients listen to each stream of this agent. See [Secure channel in compatible mode](#secure-channel-in-compatible-mode). |

Rules:

* The relay sends ``secure_open`` before the first envelope of a connection, and keeps the order of the envelopes of each connection.
* The relay never drops an envelope of a secure connection. The queue from the agent to one device holds at most 4,096 frames and 24 MiB. The frames from all devices that wait for one agent hold at most 32 MiB. Over a limit, the relay closes that device connection with ``4025``.
* The agent closes with ``4025`` too: when a device sends frames faster than the agent can read them (1,024 frames wait), when a device leaves 64 "too many requests" answers of the request channel unread, and when a chat session is too far ahead of the device.
* When the agent's tunnel closes or a new tunnel replaces it, the relay closes every secure connection of that agent with ``4012``. The device connects again.
* The agent answers an envelope for a connection ID that it does not know with ``secure_close`` and the code ``4012``.
* An agent that cannot read its key store answers each ``secure_open`` with ``secure_close`` and the code ``4024``. It makes no new key in place of the one it cannot read.
* After ``mobaide-agent key replace``, the running agent uses the new key for each new handshake, and within a few seconds closes every connection of the old key with ``4020``, never with ``4022``. So a device of the old key shows "This computer's key changed", not "This device was removed".

### Secure channel in compatible mode

In compatible mode, an agent serves the secure channel and the proto-v7 plaintext paths together. [Strict mode](#secure-channel-strict-mode) turns the plaintext paths off.

* **Session I/O.** After the open result, the agent sends the same frames as a proto-v7 attach: the state frame, ``FRAME_REPLAY``, the output chunks, ``FRAME_REPLAY_END``, and then the live frames. They go only to the device that opened the connection. When a device is more than 4 MiB of output behind, the agent does not send output with holes: it sends the same attach frames again on the same connection, with the current state of the session. For a chat session it closes the connection with ``4025`` instead, because the replay does not hold a chat timeline. The client connects again and sends ``sync``. For a session that the agent does not have, the open result is still ``ok``, and the agent sends the state frame ``stopped``, as on the plaintext path.
* **Session list.** The agent sends the current list, then each update.
* **Events.** The agent first sends the snapshot events (``sessions.changed``, ``projects.changed``, ``voice.changed``, ``agent_settings.changed``) to this device only, then each event.
* **Auto Scan.** One stream for each connection, with the same messages as the proto-v7 stream. The agent refuses the connection with ``open_refused`` when Auto Scan is not configured or too many streams are open.
* **Requests.** See [Secure channel request channel](#secure-channel-request-channel). Two more answers exist: ``429`` with ``{"detail": "too_many_requests"}`` when the agent holds 20,000 request IDs of the last 15 minutes for this device key, and ``503`` when 64 requests of one connection wait.
* **Plaintext only on demand.** A relay that sends ``"plaintext_streams": true`` in the ``capabilities`` of ``auth_ok`` reports its plaintext listeners: it sends ``plaintext_streams`` after ``auth_ok`` and each time a plaintext client of this agent connects or leaves. Each message holds all counts. While a count is zero, the agent sends that stream (the output of one session, the session list, or the events) only inside secure connections. So the traffic of a session that only enrolled devices use does not pass the relay in plaintext. A ``mobile_session_attach`` or ``request_events_snapshot`` notice also counts as one listener, in case a count message was lost. A relay without this capability gets every stream, as in proto-v7.
* **A removed device.** ``mobaide-agent devices remove`` and a remove order from an enrolled device (see [Secure channel device management](#secure-channel-device-management)) end the secure channel of a device. In compatible mode, a device with a valid relay token still reaches the plaintext paths. To block a lost device fully, the user also removes it from the account, or turns strict mode on. A client says this when the user removes a device from the list of a computer that is not in strict mode. In the same way, the browser setting refuses only the secure connections of browsers while the computer is not in strict mode, and the client says so under the setting.
* **Limits of compatible mode.** The agent still trusts the relay on the plaintext paths. So a relay that an attacker controls can ask for a plaintext stream, send its own requests, and show a paired computer under a new agent ID, for which no device has a pin. Only [strict mode](#secure-channel-strict-mode) removes these limits. A device shows each computer that it reaches in plaintext as "Not encrypted".
* **Notifications and custom agent types.** In compatible mode the agent still adds the plaintext copy of each alert to the wake notice (see [Secure channel alerts](#secure-channel-alerts)), and a ``resolved_command`` of the relay still starts a type that the agent does not have (see [Custom agent types on the agent](#custom-agent-types-on-the-agent)).
* A request that started runs to its end when its connection closes. Its response is lost, and a repeat with the same ID gets ``409``.
* The agent keeps the request IDs in memory. They do not survive an agent restart, so a device does not send a request that is not a ``GET`` again by itself.
* The agent writes each request-channel call that is not a ``GET`` to its audit log with the device key prefix, the device name and the platform. It also records each enrolment.

### Secure channel pairing code version 2

Version 2 of the pairing QR and of the pairing link carries the agent key and a one-time pairing secret. The agent adds both on the computer. The relay never receives them.

```text
MOBA2|{relay_url}|{nonce}|{trust_key_fp}|{exp_unix}|{agent_key}|{pairing_secret}|{agent_id}
```

| Field | Rule |
|-------|------|
| ``relay_url``, ``trust_key_fp``, ``exp_unix`` | As in ``MOBA1`` (docs/qr-pairing.md). |
| ``nonce`` | The relay's pairing nonce, or empty. |
| ``agent_key`` | The agent public key, 64 lowercase hex characters. |
| ``pairing_secret`` | 32 random bytes, 64 lowercase hex characters. One use. |
| ``agent_id`` | The agent ID (1 to 64 characters from ``[A-Za-z0-9_-]``), or empty. |

Exactly one of ``nonce`` and ``agent_id`` is present. So there are two kinds of code:

* **Pairing code** (``nonce`` present). The computer is not paired yet. The device claims the nonce at the relay as for ``MOBA1``, takes the ``agent_id`` from the claim response, and then enrols.
* **Enrolment code** (``agent_id`` present). The computer is already paired. ``mobaide-agent devices add`` shows it. The device must be signed in to the account that owns the agent: the agent ID must be in the agent list of that account. It makes no relay claim. The ``relay_url`` of an enrolment code refuses nothing, because a client often knows the same relay under a different URL. It only selects the error text when the agent is not in the list.

To enrol, the device opens a ``requests`` connection to the agent with the ``agent_key`` of the code as the agent key, and sends the ``pairing_secret`` in the open request. When the open result is ``ok``, the device pins the agent key.

Rules:

* The text has exactly eight fields. ``tests/protocol_fixtures/pairing/qr_payload_v2.json`` pins the parse rules for all four implementations.
* A client reads ``MOBA1`` and ``MOBA2``. Where it accepts a code, it also accepts the link form.
* The link form is ``{web origin}/pair#{base64url(code), no padding}``, as for ``MOBA1``. The fragment never reaches a server. The web page removes the fragment from the address bar and from its own storage before it uses the code, and never logs it.
* Each code that the agent shows has its own pairing secret. The agent stores only the SHA-256 hash of the secret and the expiry. The secret expires 120 seconds after ``exp_unix``, because the device connects to the agent after its relay claim.
* An enrolment code lives 10 minutes.
* The agent shows ``MOBA2`` for a new pairing. The setting ``MOBAIDE_AGENT_PAIRING_QR_VERSION=1`` in its environment or its env file brings back ``MOBA1``, which an app from before the secure channel needs: such an app cannot read ``MOBA2``. An enrolment code is always ``MOBA2``. Older agents showed ``MOBA1`` unless the setting was ``2``.
* A code holds a secret. No component writes a ``MOBA2`` text or a pairing link to a log. The agent service prints a ``MOBA2`` pairing code only to a terminal; to its log it writes that a code is ready, and ``mobaide-agent show-qr`` shows the code.
* The relay supplies ``exp_unix`` of a pairing code. The agent lets a pairing secret live at most 15 minutes, plus the 120 seconds.
* An agent ID has 1 to 64 characters from ``[A-Za-z0-9_-]``. The agent refuses a credential push with a different agent ID, and a client refuses such an ID wherever it meets one.

### Secure channel client rules

A device keeps, for each agent ID, at most one pinned agent key. These rules give every client the same behaviour.

| The device has | The agent says (hint) | The device does | The device shows |
|----------------|-----------------------|-----------------|------------------|
| A pinned key | Anything | Opens only secure connections. Sends every agent API call on the request channel. | "Encrypted" |
| No pinned key | Version 8 or higher | Uses the proto-v7 plaintext paths. | "Not encrypted. Secure this computer." with the steps to scan an enrolment code |
| No pinned key | Version 7 or lower | Uses the proto-v7 plaintext paths. | "Not encrypted. Update Mobaide on your computer." |
| A key store that it cannot read | Anything | Opens no connection to an agent. | That the keys cannot be read, and how to try again |

* **Device key.** The device makes its key at the first sign-in after the update, one key for each account. An explicit sign-out and an account deletion that the user asks for on this device delete the key and the pinned agent keys of that account. An expired session keeps them. A close code or a server message alone never deletes them. Enrolment reads the device key and never makes one. Before an explicit sign-out of an account that has a pinned agent key, the client asks first. It says that the device loses its encrypted access to the computers, and how to get it back: an approval from a phone, or a code from ``mobaide-agent devices add`` at the computer.
* **One decision for the whole device.** The relay supplies the user ID at sign-in. So a pin for an agent ID under any account on this device forbids plaintext to that agent. When the signed-in account has no pin for it, the device opens no connection to that agent and shows "This computer is secured by another account on this device." with the steps to scan a code. A user ID that is missing or not valid, or keys that are not loaded yet, also mean that the device opens no agent connection.
* **IDs.** A client treats an agent ID and a session ID as values. It refuses an agent ID that does not match ``[A-Za-z0-9_-]{1,64}``. It percent-encodes a session ID in a path and refuses one that is empty, is ``.`` or ``..``, has more than 255 bytes, or holds ``/``, ``?``, ``#`` or a control character. A user ID is valid when it matches ``[A-Za-z0-9_-]{1,64}``. A client that decides between the secure route and the plaintext route from a URL refuses a URL that it cannot read. It never sends such a request in plaintext.
* **Pairing order.** After a pairing code or an enrolment code, the device completes the ``requests`` connection with the pairing secret before it opens any other connection to that agent. While a device holds an [approval ticket](#secure-channel-approval-ticket) for an agent, it completes the ``requests`` connection with the ticket in the same way.
* **Pin.** The device pins the agent key from a code only after the open result ``ok`` of that connection. A key from a [device approval](#secure-channel-device-approval) is pinned at once. When a different key is already pinned for the agent ID, under any account on this device, the device asks the user before it pins the new key. The question names the computer and shows the fingerprint of the saved key and of the new key.
* **Browsers refused.** The open result ``browsers_refused`` means that the agent refuses browsers. The device keeps its pin, opens no plaintext connection, and shows "This computer does not accept browsers" with the steps to allow them: from an enrolled phone, or with ``mobaide-agent devices browsers allow`` at the computer.
* **Paste box.** Android, iOS and the web each have a field that takes a pairing code, an enrolment code or a pairing link as text (decision D10). On Android and iOS it also takes an [approval code](#secure-channel-device-approval). The web field explains that a browser cannot approve.
* **Refused.** The open result ``device_not_enrolled`` means that the agent no longer lists this device. The device keeps its pin, opens no plaintext connection, and shows "This device was removed from this computer" with the steps to scan a new code. A device that holds an approval ticket for the agent, or waits for a queued approval, shows the text of [Secure channel device approval](#secure-channel-device-approval) instead.
* **Approval refused.** The open result ``approval_refused`` means that the ticket of this device does not work at this agent. The device deletes the ticket, keeps its pin, opens no plaintext connection, and shows the reason in plain words with two ways in: a new approval from a phone, or a code from ``mobaide-agent devices add`` at the computer.
* **Key changed.** A handshake that fails three times in a row while the agent is online means that the device cannot prove the agent. The device shows "This computer's key changed" with the steps to pair again at the computer. It keeps trying with its normal backoff. Before the third failure it shows only its normal reconnect text.
* **Custom agent types.** An agent with the capability ``custom_agent_types`` starts its own types on the request channel (see [Custom agent types on the agent](#custom-agent-types-on-the-agent)). An older agent answers a session create for a custom agent type with ``400`` and the detail ``Custom agent types can only be launched through the relay`` on the request channel. For exactly this answer the client shows "Update Mobaide on this computer to start custom agent types." It does not send that request in plaintext.
* **Strict mode.** A device without a pin for an agent in strict mode follows the client rules of [Secure channel strict mode](#secure-channel-strict-mode).
* **Prompt for a device without a key.** The row line of a computer stays the lasting reminder. In addition, a client shows one prompt when the signed-in device first sees a computer with no pin under any account on this device, that can use the secure channel (version 8 or higher) or is in strict mode (the list hint or a refusal), and for which the device holds no approval ticket and waits for no queued approval. The prompt names all such computers: those that the device reaches without encryption, and those that refuse it. While the prompt is open, a computer whose mode changes moves to the other group; a new computer waits for the next prompt. Its choices, in this order: "Approve from your phone" (one approval covers every computer that the phone uses, also a computer that is offline), "Use a code from the computer" (``mobaide-agent devices add``), "Not now". Every choice marks the named computers as asked. When the app closes the prompt with no choice, for example to open a session from a notification, the prompt opens again on the next home screen. The device keeps the asked computers for each account with the keys of the account, so an explicit sign-out clears them: a new sign-in asks again, and a computer that appears later asks once. A computer that is too old, and a device whose key store cannot be read, get no prompt. The prompt opens only on the home screens of the app, not over a session or a pairing, enrolment or approval flow. The prompt is help for the user and no protection: only [strict mode](#secure-channel-strict-mode) refuses plaintext.
* **Pairing result.** After a device pairs a new computer with a pairing code, and ``GET /api/devices`` lists other devices of the account, the pairing result adds one line. On a phone it says that the other devices need an approval for this computer, and that each one chooses "Approve from your phone". In a browser it names the code from ``mobaide-agent devices add`` instead, because a browser cannot approve. A new computer gets the other devices of the account only in this way: one approval scan, or one code, on each.
* **Requests.** The device keeps one ``requests`` connection for each agent that it talks to. It opens the connection again when it is needed. It applies the 30-second limit and the ``503`` and ``409`` rules of the request channel. After a connection that did not open, the device answers new calls with the same ``503`` for a while instead of opening a connection for each call: 30 seconds after ``device_not_enrolled``; after failed handshakes in a row, 1 second, doubled after each one, up to 30 seconds. A connection that opens, or a new pin, ends the wait.
* **Liveness.** After the open request, the device sends a ping every 30 seconds and closes with ``4027`` when a record that it sent 90 seconds ago is not confirmed. Its clock counts the time that the device or the page was asleep. It puts records and pings on the wire through one writer.
* **Fingerprint.** A client shows the fingerprint of a pinned agent key as the SHA-256 hash of the 32 key bytes: 64 lowercase hex characters in 16 groups of four, with one space between groups. ``mobaide-agent key`` prints the same text at the computer.
* **Browser.** The secure channel needs X25519 in Web Crypto: Chrome or Edge 133, Firefox 130, Safari 17. An older browser shows "Update your browser" for a pinned agent.

### Secure channel commands at the computer

A person at the computer is the root of trust. These commands change the files that the running agent reads. No message from the relay can do the same. An enrolled device can change the device list and the settings only with [orders](#secure-channel-device-management).

| Command | Effect |
|---------|--------|
| ``mobaide-agent devices`` | Lists the enrolled devices: name, platform, the start of the device key, when added, when last seen. |
| ``mobaide-agent devices add`` | Shows an enrolment code as a QR, a text line and a link, and waits until a device uses it. |
| ``mobaide-agent devices remove <number or key start>`` | Removes a device. The running agent closes its connections within a few seconds. |
| ``mobaide-agent devices browsers [allow\|refuse]`` | Shows or changes the [browser setting](#secure-channel-browser-setting). |
| ``mobaide-agent key`` | Prints the fingerprint of the agent key. |
| ``mobaide-agent mode [strict\|compatible]`` | Shows or changes the [mode](#secure-channel-strict-mode). It asks before it turns strict mode on while no device is enrolled. While browsers are allowed, it also offers to refuse them; ``--keep-browsers`` keeps them allowed. |
| ``mobaide-agent key replace`` | Makes a new agent key, removes every device, and restarts the agent. The running agent uses the new key within a few seconds, also with ``--no-restart``. Each device shows "This computer's key changed" and must pair again. |
| ``mobaide-agent pair-qr``, ``show-qr``, ``re-pair`` | Show a pairing code, as before. The code is ``MOBA2``, or ``MOBA1`` with the version 1 setting. |

The agent keeps its key, the device list and the pairing-secret hashes in ``<prefix>/secure_channel/``, in files that only the owner can read. An update and a reinstall keep this folder. An uninstall deletes it. The agent makes its key at the first start.

### Secure channel device management

Introduced: 2026-12-08, in compatible mode. An enrolled device can list, add and remove the devices of an agent, and change the browser setting. It does so with **orders**: agent API calls that exist only on the [request channel](#secure-channel-request-channel). The relay cannot send them, because it cannot make a record. The HTTP proxy route and the agent's local HTTP port do not have these paths.

An agent that is older than this step answers each of these paths with ``404``. A client then tells the user to update Mobaide on that computer.

**Capability.** An agent that takes orders sends ``"device_orders": true`` in the ``capabilities`` of its tunnel ``auth`` message, next to ``"secure_channel": true``. The relay stores it as ``agents.supports_device_orders`` and writes it again on every handshake, so a downgrade clears it. ``GET /api/agents`` returns it as ``supports_device_orders`` (default ``false``). A client sends no add order in an approval, and no remove order in an account device removal, to an agent whose entry in the agent list has ``supports_device_orders: false``, and it queues none: that agent cannot read the order, now or later. The client tells the user to update Mobaide on that computer. Before it refuses, a phone loads the agent list again, because the online notice does not carry this value. An agent with no entry in the list (for example, when the list cannot be loaded) does not count as such an agent. The device list of a computer does not use this value: the agent itself served that list, so it takes orders. The relay controls this value. When it shows the capability for an old agent, the order gets ``404``, as without the capability. When it hides the capability for an agent that is up to date, the user reads "update this computer", and the approval and the account device removal send no order to that agent. The device list of that computer, and ``mobaide-agent devices remove`` at the computer, still remove the device.

**Read the device list:** ``GET /api/secure/devices``

```json
{
  "devices": [
    {
      "device_key": "<64 hex>",
      "name": "Pixel 8",
      "platform": "android",
      "device_id": "<relay device ID>",
      "added_at": "2026-12-08T10:00:00Z",
      "added_by": "pairing",
      "approved_by": null,
      "last_seen_at": "2026-12-08T10:05:00Z"
    }
  ],
  "refuse_browsers": false,
  "strict_mode": false,
  "this_device": "<64 hex: the device key of the caller>"
}
```

The fields of each device are the fields of the [device list](#secure-channel-device-list). ``strict_mode`` is the [mode](#secure-channel-strict-mode). An agent from before strict mode does not send it.

**Add order:** ``POST /api/secure/devices``

| Field | Type | Rule |
|-------|------|------|
| ``device_key`` | string | The public key of the new device, 64 lowercase hex characters. |
| ``name`` | string | The name of the new device, under the rule of the [device hello](#secure-channel-device-hello). |
| ``platform`` | string | ``android``, ``ios`` or ``web``. |
| ``device_id`` | string | The relay device ID of the new device, in the form of the [open request](#secure-channel-first-records). |
| ``ordered_at`` | integer | Unix seconds on the approving device when the user approved. A queued order keeps its first value. |

| Status | Body | Meaning |
|--------|------|---------|
| ``201`` | ``{"device": {…}}`` | The agent added the device: ``added_by`` is ``approval``, and ``approved_by`` is the key of the caller. |
| ``200`` | ``{"device": {…}}`` | The key is on the list already. The record does not change. |
| ``400`` | ``{"detail": "invalid_device"}`` | A field breaks its rule. |
| ``400`` | ``{"detail": "device_list_full"}`` | The list has 64 devices. |
| ``403`` | ``{"detail": "browsers_refused"}`` | ``platform`` is ``web`` and the agent refuses browsers. |
| ``403`` | ``{"detail": "browsers_cannot_approve"}`` | The record of the caller has the platform ``web``. A browser cannot add a device. |
| ``409`` | ``{"detail": "order_out_of_date"}`` | ``ordered_at`` is more than 30 days before, or more than 1 day after, the clock of the agent. |
| ``409`` | ``{"detail": "device_removed_later"}`` | A removal record of this key or this device ID is not older than ``ordered_at``. |

**Remove order:** ``POST /api/secure/devices/remove``

The body has exactly one of ``device_key`` (64 lowercase hex characters) and ``device_id`` (a relay device ID), and ``ordered_at`` (Unix seconds on the device when the user gave the order). The agent removes each record with that value. The answer is ``200`` with ``{"removed": <count>}``. The count can be 0. A body that breaks this rule gets ``400`` ``{"detail": "invalid_device"}``. The agent closes every connection of a removed key at once, with ``4022``.

**Removal records.** A queued add order can reach the agent after a removal of the same device. So ``devices.json`` also keeps a removal record for each remove order and for each removal at the computer:

* A remove order by ``device_key`` records that key. A remove order by ``device_id`` records that device ID and the key of each record that it removed. Both record what they name, also when no record matched.
* The time of the record is ``ordered_at``, but never later than the clock of the agent. For a removal at the computer, it is the clock of the agent. One rule comes first: the time is never earlier than the ``ordered_at`` of the approval that enrolled a record that the removal removed. The agent keeps that ``ordered_at`` with the device record for this purpose, and a later pairing of the same key keeps it. So the clock of an approving device that is ahead cannot keep an approval valid after the removal.
* The agent keeps a record for 31 days, and at most 512 records. When it holds 512 records, it also refuses each approval whose ``ordered_at`` is not after the time of the oldest record that it holds: a record that left the list could have refused that approval.
* An add order for a key or a device ID that has a record with a time at or after ``ordered_at`` gets ``409`` ``device_removed_later``. An [approval ticket](#secure-channel-approval-ticket) for such a key or device ID gets ``approval_refused`` with the reason ``device_removed_later``.
* A remove order always runs. A late remove can only remove too much, and the user can approve the device again. When the clock of the approving device was ahead, the time of the removal record can be ahead of the clock of the agent. A new approval with an ``ordered_at`` at or before that time then gets ``device_removed_later``, and the user approves again after that time. A pairing at the computer reads no removal record.

**Change the settings:** ``PUT /api/secure/settings`` with one or both of ``refuse_browsers`` and ``strict_mode``, each ``true`` or ``false``. The answer is ``200`` with ``{"refuse_browsers": …, "strict_mode": …}``. A body with neither key, or with a value that is not a boolean, gets ``400`` ``{"detail": "invalid_settings"}``. A browser that turns strict mode off gets ``403`` ``{"detail": "browsers_cannot_weaken"}``, and nothing changes. See [Secure channel browser setting](#secure-channel-browser-setting) and [Secure channel strict mode](#secure-channel-strict-mode). An agent from before strict mode answers a body without ``refuse_browsers`` with ``400`` ``invalid_settings``. So a client sends ``strict_mode`` only to an agent whose device list has the key ``strict_mode``.

Rules:

* A client can send an order again with no harm. An add order for a key on the list changes nothing, and a remove order for a key that is gone removes nothing.
* An order that ends with ``5xx`` changed nothing. The agent then forgets its request ID, so the same order with the same request ID runs again and does not get ``409`` ``duplicate_request``.
* A device whose record has the platform ``web`` cannot send add orders. The relay operator serves the code of the web client, and a key that such code added would outlive the browser setting. A web client does not offer approval.
* The agent writes each order to its audit log with the key prefix, the name and the platform of the caller, and the key prefix of the changed device.
* A device can remove itself. Its connections then close with ``4022``, and the response can be lost. A client does not offer this action for its own key.
* The agent checks the device list before each order, as before each request.

**Device list notice.** When the device list, the browser setting or the mode changes, the agent sends this event within a few seconds on each open secure ``events`` connection. The cause can be an order, a pairing, or a command at the computer.

```json
{"type": "secure_devices.changed", "payload": {"devices": [ … ], "refuse_browsers": false, "strict_mode": false}}
```

The payload has the same ``devices``, ``refuse_browsers`` and ``strict_mode`` as ``GET /api/secure/devices``. The event never travels on a plaintext path, and it is not in the snapshot of a new events connection.

### Secure channel browser setting

The agent setting ``refuse_browsers`` (decision D6 of the rollout plan) is ``false`` by default. While it is ``true``:

* The agent refuses the open request of a device whose record has the platform ``web``. For a device that is not on the list yet (a pairing secret or an approval ticket), the platform of its hello decides. The open result is ``browsers_refused``, and the agent closes with ``4024``. A pairing secret stays unused, and a ticket stays valid.
* Within a few seconds, the agent closes each open connection of such a device with ``4024``.
* The agent answers an add order for the platform ``web`` with ``403`` ``browsers_refused``.
* The agent keeps the records of browsers. When the setting goes back to ``false``, they connect again.

The record decides, not the hello: a browser that enrolled as a browser stays refused, also when a later web client says that it is a phone. A new pairing of a key whose record has the platform ``web`` keeps the platform ``web``.

The platform is what a device says about itself, in its hello or in its approval code. An approval ticket holds the platform that the approving device showed, and the agent refuses a ticket whose platform is not the platform of the hello. The setting refuses the devices that said that they are browsers. It cannot find a browser that says that it is a phone. So the approving device shows the platform, and the user checks it against the device in hand.

The setting lives in ``<prefix>/secure_channel/settings.json``, next to the device list. ``mobaide-agent key replace`` does not change it. The command at the computer and an order from an enrolled device change it.

The same file holds the agent [mode](#secure-channel-strict-mode). The agent's device-code pairing (``mobaide-agent pair --code``) refuses to run while the mode is ``strict``, because a typed code carries no agent key (decision D10).

### Secure channel device approval

An enrolled device can approve a new device of the same account. The new device then gets the keys of the agents, and an [approval ticket](#secure-channel-approval-ticket) for each agent that reads tickets. The new device brings each ticket to its agent itself. So the work of the approving device ends when the user approves, also for a computer that is offline. An agent that reads no tickets gets an add order from the approving device. The relay carries the agent keys and the tickets from the approving device to the new device, but it cannot read or change them.

```text
new device                     relay                      approving device           agent
  | POST /api/device-links ---> |                                 |                        |
  | <-- link_id --------------- |                                 |                        |
  | shows the approval code (QR and text) ===== scan or paste ===> |                        |
  |                             | <-- PUT sealed agent keys ----- |                        |
  |                             |     and tickets                 |                        |
  | GET /api/device-links/{id}  |                                 |                        |
  | <-- sealed agent keys ----- |                                 |                        |
  | opens them with the link secret, pins each agent key, stores each ticket               |
  | -- requests connection: open request with approval_ticket ---------------------------> |
  | <-- open result ok -------------------------------------------- device enrolled ------ |
```

The new device tries the last two steps again with its normal reconnect backoff until the computer is online. For an agent that reads no tickets, the approving device sends an add order on its own request channel before the ``PUT`` (step 3 of **Approving device**).

**Capability.** An agent that reads tickets sends ``"approval_tickets": true`` in the ``capabilities`` of its tunnel ``auth`` message, next to ``"device_orders": true``. The relay stores it as ``agents.supports_approval_tickets`` and writes it again on every handshake, so a downgrade clears it. ``GET /api/agents`` returns it as ``supports_approval_tickets`` (default ``false``). The relay controls this value, and that gives it no access: only the agent decides whether a ticket is valid. When the relay hides the capability for an agent that is up to date, the approving device sends an add order, as for an older agent. When the relay shows the capability for an older agent, that agent ignores the ticket and answers ``device_not_enrolled`` (see step 7 of **New device**).

**Approval code.** The new device shows it as a QR and as text that the user can copy.

```text
MOBAE|{link_id}|{exp_unix}|{device_key}|{link_secret}|{device_id}|{platform}|{name}|{caps}
```

| Field | Rule |
|-------|------|
| ``link_id`` | 32 lowercase hex characters, from the relay. |
| ``exp_unix`` | When the link expires, from the relay. ASCII decimal digits with an optional leading ``-``, and a value that fits a signed 64-bit integer. No ``+``, no leading zero, and no ``-0``. |
| ``device_key`` | The public key of the new device, 64 lowercase hex characters. |
| ``link_secret`` | 32 random bytes that the new device made for this code, 64 lowercase hex characters. It stays in the memory of the new device. |
| ``device_id`` | The relay device ID of the new device, in the form of the open request. A client reads it in lower case. |
| ``platform`` | ``android``, ``ios`` or ``web``. |
| ``name`` | base64url of the UTF-8 device name, with no padding. The name follows the rule of the [device hello](#secure-channel-device-hello). |
| ``caps`` | What the new device can read: 1 to 8 names with ``,`` between them. A name has 1 to 16 characters from ``[a-z0-9_]`` and occurs once. The name ``ticket`` means that the device reads approval tickets. A client ignores a name that it does not know. |

* The text has exactly nine fields. A client refuses a text that breaks a rule. ``tests/protocol_fixtures/secure_channel/device_link.json`` pins the parse rules.
* **Code without caps.** A client from before approval tickets shows ``MOBAD|…`` with the same first eight fields and no ``caps``. That text has exactly eight fields. A phone reads both texts. A ``MOBAD`` code is a code with no caps, so its device gets no ticket. Each client of this version shows ``MOBAE`` with the name ``ticket``. The approving device reads the caps from the code in hand, not from the relay.
* The code holds a secret. No component writes it to a log or sends it to a server.
* A phone app accepts an approval code in its paste box for a pairing code.

**Relay routes.** Each route needs the signed-in user, with the same token as ``GET /api/devices``. The relay keeps the links in memory only, so a relay restart ends them.

| Route | Caller | Body | Answer |
|-------|--------|------|--------|
| ``POST /api/device-links`` | New device | None | ``201`` ``{"link_id": "<32 hex>", "expires_at": <unix seconds>}`` |
| ``GET /api/device-links/{link_id}`` | New device | None | ``200`` ``{"status": "waiting"}``, or ``{"status": "ready", "sealed": "<base64url>"}`` |
| ``PUT /api/device-links/{link_id}`` | Approving device | ``{"sealed": "<base64url>"}`` | ``204`` |
| ``DELETE /api/device-links/{link_id}`` | New device | None | ``204``, also for an unknown link |

* A link lives 10 minutes from its start.
* A link belongs to the account that made it. For another account, and for an unknown or expired link, the answer is ``404`` ``{"detail": "link_not_found"}``.
* A link takes one sealed value. A second ``PUT`` gets ``409`` ``{"detail": "link_used"}``.
* ``sealed`` has 1 to 131,072 characters of base64url with no padding. Another value gets ``422``.
* An account has at most 5 links at one time, waiting or ready. One more gets ``429`` ``{"detail": "too_many_links"}``.
* The relay never writes a sealed value to a log.

**Sealed agent keys.** The approving device seals one JSON object with AES-256-GCM:

| Part | Value |
|------|-------|
| Key | The 32 bytes of the link secret. One link secret seals one value only. |
| Nonce | 12 random bytes. |
| Associated data | ASCII ``MobaideDeviceLink`` (17 bytes), the byte ``0x01``, the 32 ASCII characters of ``link_id``, and the 32 bytes of ``device_key``. |
| ``sealed`` | base64url with no padding of the nonce, then the ciphertext with its 16-byte tag. |

The plaintext is one UTF-8 JSON object of at most 65,536 bytes:

| Field | Type | Rule |
|-------|------|------|
| ``approved_by`` | object | ``name`` and ``platform`` of the approving device, under the rules of the device hello. |
| ``agents`` | array | 0 to 64 objects. Each has ``agent_id`` (the agent ID rule), ``agent_key`` (64 lowercase hex characters) and ``order`` (``ticket``, ``sent`` or ``queued``). An object with the order ``ticket`` also has ``ticket``: the [approval ticket](#secure-channel-approval-ticket) for that agent, 1 to 1,024 characters of base64url with no padding. With another order, the new device ignores ``ticket``. An ``agent_id`` occurs once. |

Both sides ignore keys that they do not know. The new device refuses the whole value when it cannot open it or when a rule fails. It then pins nothing and stores no ticket. So a value that the relay made or changed has no effect. The new device cannot check a ticket itself. Only the agent can.

**Approving device.** The device must be enrolled with at least one agent of the account. It cannot be a browser (see [device management](#secure-channel-device-management)).

1. It reads the code from its camera or from its paste box. It refuses a code that breaks a rule, a code whose ``exp_unix`` passed more than 60 seconds ago, and a code with its own device key.
2. It shows the name and the platform of the new device, and asks the user to approve. For the platform ``web`` it first warns: the Mobaide server sends the code of the web client, so a person who controls that server could use the browser to reach the user's computers. The user approves only a browser that they use.
3. It handles each agent of the account that has a pinned key under this account, one time for each agent ID, also when the agent list of the relay names an agent twice. The first rule that fits decides:
   * **Not usable.** The open result of the agent already says that this device cannot use it: removed, key changed, or its own approval on the way (a queued order, or a ticket of its own that the agent did not take yet). The device makes no ticket and sends no order, and it removes such an order from the queue when the order attempt shows it. It reports that agent as not approved and leaves it out of the sealed value.
   * **Ticket.** The code has the cap ``ticket``, and the list entry of the agent has ``supports_approval_tickets: true``. The device makes a ticket from the values of the code and ``ordered_at``, and marks the agent ``ticket``. It sends no add order and puts nothing in the [order queue](#secure-channel-order-queue). The agent can be offline.
   * **Add order.** The list entry of the agent has ``supports_device_orders: true``. The device sends an add order with the values of the code and ``ordered_at``. When the agent is offline, or the order gets no answer, it keeps the order (see [order queue](#secure-channel-order-queue)) and marks the agent ``queued``. An order that gets ``200`` or ``201`` marks the agent ``sent``. An order that gets any other answer leaves the agent out of the sealed value.
   * **Neither.** The device sends and queues nothing (see [capability](#secure-channel-device-management)). It reports that agent as not approved with "Update Mobaide on this computer" and leaves it out of the sealed value.
4. It seals the agents with their pinned keys and their tickets, and sends the value with ``PUT``.
5. It shows the result for each computer: approved, waiting until the computer is online (a queued order), or not approved with the reason. For a ticket it shows "Approved. The device connects when this computer is online." and does not say that Mobaide must stay on this device. It names each computer of the account that can use the secure channel and that it has no pinned key for as not included.

**New device.**

1. It needs its device key. When it cannot read its key store, it offers no approval.
2. It starts a link, makes the link secret, and shows the code. It asks for the link every 2 seconds until it is ready, the user cancels, or the answer is ``404`` (the code expired).
3. It opens the value and checks every rule.
4. For each agent, it compares the key with the pin of the signed-in account. Pins of other accounts on this device do not count. With no pin, it pins the key at once: the key came from an enrolled device, so the open result ``ok`` is not needed first. With the same key, nothing changes. With a different key, it asks the user first, as for a pairing.
5. It stores the ticket of each agent whose key is now pinned, with the name of the approving device and the time. It stores no ticket for an agent whose different key the user did not accept. It follows the rules of [Secure channel approval ticket](#secure-channel-approval-ticket) for each stored ticket.
6. It deletes the link.
7. While the device holds a ticket for an agent, it shows "Approved by <name of the approving device>. Connecting…" when the computer is online, and "Approved by <name of the approving device>. Waiting for this computer to come online" when it is not. It does not say that Mobaide must stay on the approving device. The open result ``device_not_enrolled`` then means that the agent cannot read tickets (an older version). The device keeps the ticket and shows "Update Mobaide on this computer", and also offers the code from ``mobaide-agent devices add`` at the computer.
8. For an agent with the order ``queued``, the open result ``device_not_enrolled`` means that the order has not reached the computer yet. Until the first open result ``ok`` from that agent, the device shows "Waiting for the approval to reach this computer" with the name of the approving device, and not "This device was removed from this computer".

### Secure channel approval ticket

Introduced: 2026-12-13, no version change. A ticket is the approval of one new device for one agent, in a form that the new device carries to the agent. The agent trusts an add order because of the channel that it arrives on. A ticket has its own proof, so any connection of the new device can deliver it, at any later time.

Device keys and agent keys are X25519 keys, so there is no signature. The proof is a tag with a key that only the approving device and the agent can compute:

| Part | Value |
|------|-------|
| Shared secret | X25519 of the private key of the approving device and the agent public key. The agent gets the same value from its private key and the approver key. An all-zero result is refused. |
| Ticket key | HKDF-SHA256 (RFC 5869) of the shared secret, with an empty salt, the info ASCII ``MobaideApprovalTicket``, and 32 bytes of output. |
| Cipher | AES-256-GCM with a 16-byte tag. |
| Nonce | 12 random bytes, new for each ticket. |
| Associated data | ASCII ``MobaideApprovalTicket`` (21 bytes), the byte ``0x01``, one byte with the length of the agent ID, the agent ID as UTF-8, the 32 bytes of the approver key, and the 32 bytes of the key of the new device. |
| Plaintext | One UTF-8 JSON object: ``{"v":1,"platform":"web","device_id":"<relay device ID>","ordered_at":<unix seconds>}``. ``platform``, ``device_id`` (in lower case) and ``ordered_at`` have the rules of the [add order](#secure-channel-device-management). |
| Ticket | base64url with no padding of: the byte ``0x01`` (the ticket version), the 32 bytes of the approver key, the nonce, and the ciphertext with its tag. About 210 characters, and at most 1,024. |

What this gives:

* **Authentic.** Only the holder of the approver private key or of the agent private key can make the tag. The agent is the only side that checks a ticket, so this is as strong as a signature here. The relay and the new device cannot make or change a ticket.
* **Bound to the new device.** The key of the new device is in the associated data. The agent takes that key from handshake message 1, which the device proved with its private key. So a ticket that another device presents does not open.
* **Bound to one agent.** The agent ID is in the associated data, and the shared secret belongs to one agent key. A ticket for one computer does not open at another. After ``mobaide-agent key replace``, no older ticket opens.
* **Bound to what the user saw.** The platform is in the ticket, and the hello must say the same platform. The name is not in the ticket. The agent takes it from the hello, as at pairing.
* **No state on the agent.** The agent keeps nothing for a ticket. A ticket that arrives again after the enrolment changes nothing: the device is on the list, and the agent does not read the ticket. After a removal, the removal record refuses it.

**Agent checks.** The agent reads ``approval_ticket`` of an open request only on a ``requests`` connection, and only when the device key is not on the device list and the request has no pairing secret. It then runs these checks in order. The first one that fails decides the answer.

| Step | Check | Fails with |
|------|-------|------------|
| 1 | The ticket is a string of 1 to 1,024 characters of base64url with no padding. It decodes to at least 61 bytes, and its first byte is ``0x01``. | ``ticket_invalid`` |
| 2 | The approver key is on the device list. | ``approver_not_enrolled`` |
| 3 | The record of the approver has a platform other than ``web``. | ``approver_is_browser`` |
| 4 | The ticket opens with the ticket key and the associated data. The agent reads the plaintext only after this step. | ``ticket_invalid`` |
| 5 | The plaintext is a JSON object. ``v`` is ``1``. ``platform`` is the platform of the hello. ``device_id`` is the device ID of the open request. ``ordered_at`` is an integer. | ``ticket_invalid`` |
| 6 | ``ordered_at`` is at most 30 days before and at most 1 day after the clock of the agent. | ``order_out_of_date`` |
| 7 | No [removal record](#secure-channel-device-management) of the device key or of the device ID has a time at or after ``ordered_at``. | ``device_removed_later`` |
| 8 | ``platform`` is not ``web``, or the agent accepts browsers. | Open result ``browsers_refused``, close code ``4024`` |

After the last check the agent enrols the device: ``added_by`` is ``approval``, ``approved_by`` is the approver key, and the name comes from the hello. It writes the audit log line of an add order, with the key prefix of the approver and of the new device, and sends the [device list notice](#secure-channel-device-management).

* A failure of step 1 to 7 gives the open result ``{"ok": false, "error": "approval_refused", "reason": "<the code of the step>"}`` and the close code ``4023``. A client treats a reason that it does not know as ``ticket_invalid``.
* A removed approver cannot leave working tickets behind (step 2). A browser cannot approve (step 3), for the same reason as ``browsers_cannot_approve`` of the add order.
* A full device list gives ``open_refused``, as at pairing. The ticket stays valid.
* The ticket costs the agent one X25519, one HKDF and one AES-GCM step, inside a handshake that the device already paid for. The limit of 64 waiting connections bounds this work.
* The agent does not show or log a ticket.

**Approving device.** It makes one ticket for each agent (see step 3 of [Secure channel device approval](#secure-channel-device-approval)), with a new nonce each time. ``ordered_at`` is the time when the user approved. It keeps no copy of a ticket. A browser makes no ticket.

**New device.**

* It stores each ticket next to the pin of its agent, in the same protected store, for the signed-in account. It never writes a ticket to a log and never sends it to the relay outside a secure channel.
* While it holds a ticket for an agent, each open request of its ``requests`` connection to that agent has ``approval_ticket``. It opens that connection before any other connection to the agent, and it can open it only for the ticket when the agent list shows that the agent is online.
* It deletes the ticket after the first open result ``ok`` of such a connection, after the open result ``approval_refused``, 30 days after it stored the ticket, when the pin of the agent changes or goes away, and at the sign-out that deletes the keys.
* It keeps the ticket after every other open result (``browsers_refused``, ``open_refused``, ``device_not_enrolled``), after a failed handshake, and after any close code. A close code alone never deletes a ticket.
* The reasons in plain words: ``approver_not_enrolled`` "The device that approved this one is no longer on this computer's list." ``approver_is_browser`` "A browser cannot approve a device." ``order_out_of_date`` "The approval is too old." ``device_removed_later`` "This device was removed from this computer after the approval." ``ticket_invalid`` and unknown reasons "This computer did not accept the approval."

### Secure channel order queue

A client keeps each order that did not reach its agent, and sends it later.

* The queue is stored on the device, one for each account. An entry holds the agent ID, the order path, the body, the request ID, the time it was made, and the name of the device that the order adds or removes (for the list below; the name stays on the device and is not sent). An older entry without a name shows "a device". The queue holds at most 200 entries. When it is full, the client keeps no new entry and tells the user that the order was not saved. An entry older than 30 days goes away.
* Add orders and remove orders go into the queue, also a remove from the device list of a computer. A change of the browser setting does not: when it fails, the switch goes back and the client says why. An order for an agent whose list entry has ``supports_device_orders: false`` does not go into the queue. An approval with an [approval ticket](#secure-channel-approval-ticket) sends no order, so it puts nothing in the queue.
* When a ``requests`` connection to an agent opens, the client sends the entries for that agent in order, each with its stored request ID. When the agent list shows that the agent is online and the queue has entries for it, the client can open that connection for them.
* An entry goes away only after an answer from the agent, inside the secure channel, with ``2xx``, ``400``, ``403``, ``404`` or ``409``. Any other answer (for example ``401``, ``429``, ``503``, ``504``) keeps it. A close code, an open result, and an error that the client makes itself count as no answer, and no answer keeps it too.
* **Account device removal.** When the user removes a device from the account, the client also sends a remove order with that ``device_id`` to each agent with a pinned key under this account. An agent that is offline gets it from the queue. An agent whose list entry has ``supports_device_orders: false`` gets no order, and its result tells the user to update Mobaide on that computer. The client shows the result for each computer. The relay supplies the device ID and the online state, so this path depends on the relay. The device list of each computer, and ``mobaide-agent devices remove`` at the computer, do not. A computer of the account that can use the secure channel, and that this device has no pinned key for, gets no order. The client shows that computer in the result as not removed, with the two ways to remove the device there. The result says that the computers removed the device only when each one did.
* **Waiting orders.** While the queue of the account has entries, the account devices screen lists them under "Waiting orders": one row for each entry, with what ("Remove <device>" or "Approve <device>"), which computer, and since when, and the note that this device sends it when the computer is online and Mobaide is open here. A row leaves when its entry leaves the queue.
* **Sign-out.** An explicit sign-out deletes the queue with the keys. When the queue has entries, the sign-out question names their count, says that they are lost, and names the other ways: the device list of that computer from another phone, or ``mobaide-agent devices remove`` at the computer.
* **Where the queue lives.** The queue is only on the device that made the order. Where an order waits, the client says that this device sends it when the computer is online, so Mobaide must stay on this device. The new device of a queued approval names the approving device in the same way, and also offers the code from ``mobaide-agent devices add`` at the computer. A ticket does not wait in a queue: the new device holds it, and no client says that Mobaide must stay on the approving device.

### Secure channel strict mode

Introduced: 2026-12-09, no version change. Strict mode is off by default. The user turns it on for one agent, at the computer or from an enrolled device. An agent in strict mode serves only the secure connections of enrolled devices. So a relay that sends its own requests reaches nothing on that computer.

**The setting.** The key ``mode`` in ``<prefix>/secure_channel/settings.json`` is ``compatible`` (the default) or ``strict``. A file that cannot be read counts as ``strict``. Only these two things change the value:

* The command at the computer: ``mobaide-agent mode strict`` or ``mobaide-agent mode compatible``. ``mobaide-agent mode`` shows the value. Before it turns strict mode on while no device is enrolled, the command asks for a confirmation (or takes ``--yes``), because no device can then reach the computer. While browsers are allowed, it also offers to refuse them (see **Browsers** below). The answer is yes unless the user says no: ``--yes`` and a run outside a terminal take it, and ``--keep-browsers`` keeps browsers allowed.
* An order from an enrolled device: ``PUT /api/secure/settings`` with ``"strict_mode": true`` or ``false``, and ``"refuse_browsers": true`` in the same body when the user also refuses browsers (see [Secure channel device management](#secure-channel-device-management)).

The running agent applies a change within a few seconds, also when the command at the computer made it in another process.

**What the agent refuses.** In strict mode the agent takes nothing from the relay that is not a record of a secure channel:

| From the relay | The agent in strict mode |
|----------------|--------------------------|
| ``proxy_request`` (the HTTP proxy route ``/proxy/{agent_id}/…``) | Runs nothing. Answers ``403`` with ``{"detail": "secure_channel_required"}``. |
| ``create_session`` and ``stop_session`` (legacy control messages) | Runs nothing. Answers ``session_create_failed`` or ``session_stop_failed`` with the error ``secure_channel_required``. |
| ``mobile_session_attach``, ``request_events_snapshot`` | Sends nothing. |
| ``open_autoscan`` | Answers ``close_autoscan`` with the reason ``secure_channel_required``. |
| Session input on ``CH_SESSION_IO``, Auto Scan input on ``CH_AUTOSCAN`` | Drops it. |
| ``plaintext_streams`` | Ignores the counts. The agent sends no session output, session list or event outside a secure channel. |
| ``resolved_command`` and ``resolved_name`` | Never reach a session create, because no plaintext path runs. |

* The agent drops every other control message of the relay before a handler runs, unless it is one of ``ping``, ``secure_open``, ``secure_close``, ``close_autoscan``, ``mobile_session_detach``, ``agent_manifest_update`` and ``agent_uninstall``. So a message type that a later version adds is refused in strict mode until this section allows it.
* The secure connections do not change. The agent accepts the open request of an enrolled device, of a device that brings a valid pairing secret from a code that this computer showed, and of a device that brings a valid [approval ticket](#secure-channel-approval-ticket) of an enrolled phone.
* The device-code pairing at the computer (``mobaide-agent pair --code``) stays refused (decision D10).
* The update notice, the credential push at pairing, ``ping`` and ``agent_uninstall`` do not change in this step.
* The agent sends only the wake notice of each alert (see [Secure channel alerts](#secure-channel-alerts)).
* The agent's local HTTP port on ``127.0.0.1`` does not change. Programs on the computer use it, and the relay cannot reach it.

**The relay.** The agent tells the relay its mode, so that a client gets a clear answer and does not wait in silence:

* While the agent is in strict mode, the ``capabilities`` of its tunnel ``auth`` message hold ``"strict_mode": true``.
* After each change, the agent sends the ``CH_CONTROL`` message ``{"type": "secure_mode", "strict": true}`` (or ``false``).
* The relay stores the mode as ``agents.strict_mode``. It writes it at each handshake (from the capability, so an agent without it counts as ``false``) and when the tunnel ends. A ``secure_mode`` message changes the mode of the live tunnel only. ``GET /api/agents`` returns it as ``strict_mode`` (default ``false``): the mode of the live tunnel for an online agent, and the stored mode for an offline agent. The ``agent.status_changed`` event with ``online: true`` carries it as ``strict_mode``. The relay sends that event again after each ``secure_mode`` message that changes the mode, so the clients follow a change within a few seconds.
* While the agent is in strict mode, the relay closes each plaintext WebSocket of that agent (the routes ``/relay/ws/session/…``, ``/relay/ws/sessions/…``, ``/relay/ws/events/…`` and ``/relay/ws/autoscan/…``) with ``4026`` and the reason ``secure_channel_required``. It answers each request on ``/proxy/{agent_id}/…`` with ``403`` and ``{"detail": "secure_channel_required"}``, and forwards nothing. It does not count these attempts as plaintext use.

These answers of the relay are only hints. The agent refuses by itself in each case.

**Clients.**

* **A device that is not enrolled.** A device without a pinned key for the agent that gets ``4026`` on a plaintext connection, or ``403`` ``secure_channel_required`` from the proxy route, shows "This computer accepts only encrypted devices" with two ways in: approve this device from an enrolled phone, or scan a code from ``mobaide-agent devices add`` at the computer. It tries a plaintext connection to that agent again at most once in 30 seconds.
* **The list hint.** A device without a pinned key for an agent whose entry in the agent list has ``strict_mode: true`` shows the same text at once, online or offline, and opens no plaintext connection to that agent while the value stays ``true``. The value is a hint of the relay: it selects text and can hold back a plaintext try. It never opens a route, and a device with a pin ignores it. With ``false`` or no value (a relay from before this field), ``4026`` and ``403`` still decide. When the value goes from ``true`` to ``false``, the agent left strict mode: the device forgets its refusals of that agent, so the next plaintext try does not wait out the 30 seconds.
* **The switch.** An enrolled device shows the setting on the device list of the computer when the answer of ``GET /api/secure/devices`` has the key ``strict_mode``. An older agent does not send the key, and the client then shows no switch.
* **The warning.** Before the client turns strict mode on, it lists the devices of the account (``GET /api/devices``) whose ``device_id`` is not on the device list of the computer. It says that these devices lose access to this computer until they are enrolled, and that apps from before the secure channel cannot reach it. The user confirms. With no such device, the client still asks for a confirmation. While the agent allows browsers, the same question offers to refuse them too, and this choice starts on. A browser says that it then loses its own access. When the user keeps the choice, the client sends ``"refuse_browsers": true`` and ``"strict_mode": true`` in one order.
* **Turning it off.** Before a phone turns strict mode off, it asks first. It says that the computer then accepts connections that are not encrypted again, and that the Mobaide server can read them and send its own requests.
* **No phone on the list.** When a browser asks the question and the device list of the computer has no phone, the choice to refuse browsers starts off, and the browser warns that with browsers refused no device can reach the computer until a code from ``mobaide-agent devices add``.
* **A failed order.** When the order fails, the switch goes back, and the client says why.
* **Browsers.** A browser can turn strict mode on but not off. The agent answers an order that turns it off from a device whose record has the platform ``web`` with ``403`` and ``{"detail": "browsers_cannot_weaken"}``. The operator serves the code of the web client, and a weaker mode would outlive the browser setting. This rule and the rule for add orders are defence in depth only: an enrolled browser can start sessions on the computer, so it can reach everything that the computer can. The web client shows the switch as on and says how to turn it off: from an enrolled phone, or with ``mobaide-agent mode compatible`` at the computer.

### Secure channel alerts

Introduced: 2026-12-09, no version change. An alert tells a device that a session needs the user. In strict mode no alert content leaves the computer outside a secure channel.

* **The full alert.** It is the ``session.attention`` event on the agent's events stream, with the whole session row: title, workspace, kind and request. A device reads it on its secure ``events`` connection. This does not change.
* **The wake notice.** The agent also sends the relay the ``CH_CONTROL`` message ``user_event`` with the kind ``session.attention``. In strict mode its payload holds only these fields:

| Field | Rule |
|-------|------|
| ``session_id`` | The session. |
| ``reason`` | The attention reason. |
| ``request_id``, ``request_tool_kind`` | Only for ``awaiting_permission`` with a request that a notification can answer (see [Delta 2026-11-27: answer a chat permission from the notification](#delta-2026-11-27-answer-a-chat-permission-from-the-notification)). The ID is random, and the tool kind is a category. Neither holds the text of the request. |

* **The plaintext copy.** In compatible mode the agent adds ``title``, ``project_name``, ``exit_reason``, ``kind`` and ``kind_label`` for apps from before this step, as before. Stage 5 removes the copy.
* **The relay.** It builds the push text from ``reason`` and ``request_tool_kind`` only, with the table below, also when the payload holds a title. The account-wide ``session.attention`` event holds the wake notice fields and ``agent_id``, and the fields of the plaintext copy only when the agent sent them. The relay writes none of these values to its log.

| ``reason`` | Title | Body |
|------------|-------|------|
| ``awaiting_permission`` | ``Permission needed`` | ``A session wants to run a command`` and the other phrases of the tool kinds (Delta 2026-11-27). With no known tool kind: ``A session is waiting for your approval``. |
| ``awaiting_os_permission`` | ``Action needed on your Mac`` | ``A session is paused — your Mac is asking to allow file access. Approve it on the Mac to continue.`` |
| ``turn_finished`` | ``Your move`` | ``A session finished its turn — tap to continue`` |
| ``turn_failed`` | ``Turn failed`` | ``A session hit an error — tap to see what happened`` |
| ``ended`` | ``Session ended`` | ``A session ended`` |

Another reason gives no push. The push keeps ``session_id``, ``agent_id``, the collapse key and the ``CHAT_PERMISSION`` category, as before. It also carries ``reason``, and for a permission alert ``request_tool_kind`` when it is one of the known tool kinds, and ``"mutable-content": 1`` in ``aps``. These values hold no text of the session: the text of the table already shows them.

* **Clients.** A client takes the title, the workspace and the request of an alert only from the agent: from the session row that its agent connection carries (the ``session.attention`` and ``session.updated`` events, and the session list). It never takes them from the account-wide event or from a push. When it has no row for the session, it shows the text of the table.
* Android posts alerts from the events connection of its foreground service, as before.
* iOS posts local alerts from its events connection, as before. While the app does not run, a Notification Service Extension replaces the text of the push with the title, workspace and kind of the session from a cache on the phone, and sets the computer name as the subtitle when the account has more than one computer. The app writes the cache from the session rows of its agent connections and from the agent list. The cache holds no request text, is readable after the first unlock only, and an explicit sign-out and an account deletion delete it. For a session that is not in the cache, or on any error, the push shows the text of the table (decision D9). Nothing new leaves the computer or the phone.
* The web client gets the account-wide event and reads the row of that session from its connection to the agent. For an agent that the tab has no connection to, it shows the text of the table.

### Custom agent types on the agent

Introduced: 2026-12-09, no version change. Each agent keeps its own custom agent types and finds the launch command itself. The agent's own list wins over a command that the relay adds, and on the request channel and in strict mode no command of the relay reaches a session create. So a custom agent type starts on the request channel and in strict mode.

**Capability.** The ``capabilities`` of ``GET /api/version`` hold ``"custom_agent_types": {"local": true}``, and the ``capabilities`` of the tunnel ``auth`` message hold ``"custom_agent_types": true``. A client uses the list of the agent only for an agent with this capability. For another agent it uses the account list of the relay ([Custom-type REST registry](#custom-type-rest-registry)), as before.

**Storage.** The agent keeps the types in ``custom_agent_types.json``, next to ``projects.json``, in a file that only the owner can read. An update and a reinstall keep it. An uninstall deletes it. The types of one computer do not sync to another computer.

**Routes.** They exist on the request channel, on the proxy route in compatible mode, and on the agent's local port.

| Route | Body | Answer |
|-------|------|--------|
| ``GET /api/custom-agent-types`` | None | ``200`` ``{"types": [<type>, …]}``. The types are in the order of ``created_at``, then ``id``. |
| ``POST /api/custom-agent-types`` | ``{"name", "command"}`` | ``201`` ``<type>``. |
| ``PATCH /api/custom-agent-types/{id}`` | ``{"name"?, "command"?}`` | ``200`` ``<type>``. At least one field. |
| ``DELETE /api/custom-agent-types/{id}`` | None | ``204``. |

* ``<type>`` is ``{"id", "name", "command", "created_at", "updated_at"}``, the row shape of the account list. ``id`` has 12 lowercase hex characters, and the session kind of the type is ``custom_<id>``. The times are ISO 8601, UTC.
* The rules are those of the account list: ``name`` has 1 to 60 characters after trimming, and is unique on the computer with ASCII case folding. ``command`` has 1 to 1000 characters after trimming. No field holds a NUL character. A computer has at most 20 types.
* Errors: ``404`` ``{"detail": "Custom agent type not found"}`` for an unknown ID; ``409`` for the limit or a name that is taken, each with its own ``detail``; ``422`` for a body that breaks a rule, an empty ``PATCH`` body and a blank field.

**No import.** The types of the account list do not move to the agent. The relay stored their commands, so they are not trusted on the computer. The user adds a type again on each computer that has the capability. The new type gets a new ID, so the saved shortcuts of the old kind do not apply to it.

**Event.** After each change the agent sends ``custom_agent_types.changed`` on its events stream, with the payload of ``GET /api/custom-agent-types``. The snapshot of a new events connection holds this event too.

**Session create.** For ``cli: "custom_<id>"`` (``POST /api/sessions`` on every path, and the legacy ``create_session`` message), the agent takes the command and the name (``kind_label``) from its own list.

* The agent uses its own list first. So a command that the relay adds to a session create cannot replace the command of a type that the computer has. In compatible mode the relay can still send its own requests, including changes to the list (see the limits of [compatible mode](#secure-channel-in-compatible-mode)). Strict mode does not undo such changes.
* When its list has no such ID, a ``resolved_command`` that the relay added still starts the session, but only on a plaintext path in compatible mode. This serves apps from before this step.
* Else the answer is ``404`` ``{"detail": "Custom agent type not found"}``, or ``session_create_failed`` on the control path.
* The request channel removes ``resolved_command`` and ``resolved_name`` from every body, as before.

**Relay.** On the proxy route, the relay adds the command of its account list to a session create with a custom ``cli``, as before. When its list has no such ID and the live tunnel sent the capability ``custom_agent_types``, it forwards the request without ``resolved_*`` fields, and the agent answers.

**Clients.**

* A client reads the types of a computer from its agent, and creates, edits and deletes them there. The editor says that the type belongs to this computer. The list follows ``custom_agent_types.changed``.
* The account list and the ``custom_type.*`` user events still serve agents without the capability.
* When the user deletes a type on an agent, the client keeps the saved shortcuts of that kind, because another computer can have a type with the same ID.
* A ``404`` "Custom agent type not found" from a session create means that the type is gone: the client says so and reads the list again.

### Secure channel rollout counts

The relay counts device connections for the release gates. It records no content.

* The ``monitoring.sample`` log line has ``channel_connections``: counts since the relay started, with keys of the form ``{secure|plaintext}|{agent version}|{android|ios|web|unknown}``.
* The device registry has ``last_secure_at`` and ``last_plaintext_at`` for each device. The relay writes each value at most once in 10 minutes. A plaintext proxy request also sets ``last_plaintext_at``.
* The ``monitoring.sample`` log line also has ``secure_closes``: secure connections that ended with a code from 4020 to 4027, since the relay started, with keys of the form ``{code}|{android|ios|web|unknown}``. The code is the one that ended the connection: a close that the relay ordered (its own, or the agent's ``secure_close``), else the close frame of the device.
* The table ``secure_channel_daily`` counts, for each device and UTC day, the secure connections that opened (event ``opened``) and the ends with each of these codes (event ``close_{code}``). A handshake failure is an end with 4020. The relay writes the counts once a minute, and a restart loses at most that minute. It deletes rows after 35 days, and the rows of a device that is no longer in the registry.
* ``deploy/prod/secure_channel_gate.py`` reads these values and prints the numbers of gate G2. It only reads.

### Delta 2026-12-04: line clear on submit

No version change: the frame layout and the bytes the apps send stay the same. Only the agent changes.

Android and iOS put ``0x01 0x0B`` (Ctrl+A, Ctrl+K) at the start of every submit (``m``) payload, to clear the input line before the text. Readline, zle and the CLI TUIs read them as "go to the start of the line, delete to the end". A program without such keys took them as text: cmd.exe ran every message as the command ``^A``. The agent now sends the two bytes only where they work:

| Who reads the line | What the agent sends in their place |
|---|---|
| A Linux or macOS terminal in canonical mode (``ICANON`` on: dash, ``read``, a password prompt) | The terminal's kill character (``VKILL``, normally Ctrl+U) |
| cmd.exe at its own prompt (a Windows terminal session whose cmd.exe has no child process) | Esc |
| A program that such a cmd.exe runs (PowerShell, Python, ssh, …) | Nothing: the two bytes are dropped, because Esc can mean something else there |
| Anything else (readline, zle, the CLI TUIs, custom agent commands) | ``0x01 0x0B``, as before |

* A replacement goes out as its own PTY write, and the agent waits 0.2 s (``LINE_CLEAR_DELAY_SECONDS``) before the rest of the payload. ConPTY reads Esc as the Esc key only when it arrives alone.
* The web client has no command field and sends no ``m`` frame.
* An older agent passes the two bytes on: with it, cmd.exe still runs ``^A``.

### Delta 2026-12-10: agent tunnel read deadline

No version change. Only the agent changes.

* The relay sends the agent the ``CH_CONTROL`` message ``{"type": "ping"}`` every ``WS_PING_INTERVAL`` seconds (20 by default). This value must stay at 30 or less.
* After ``auth_ok``, the agent aborts a tunnel that brings no data for 90 seconds (``RELAY_READ_TIMEOUT``, ``0`` turns the check off), and dials again with its usual backoff. Data counts when it arrives on the socket, not when the agent's reader takes it, so a slow handler alone does not trip the deadline. Before, a path that dropped packets without a reset kept the computer offline until TCP gave up, many minutes later.
* The agent aborts the connection and does not send a close frame, because a close first waits for the send buffer, which does not drain on a dead path.
`. At most 200 IDs, no duplicates → else ``422``.
* An ID that the account does not own is skipped. An owned agent that the list does not name loses its place.
* ``GET /api/agents`` lists the placed agents first, in their order, then the others, newest first. Clients show the online agents first and keep this order inside the online and the offline part, so a client sends the whole order: online agents, then offline agents.
* A change pushes the user event ``agent_order.updated`` with ``{"agent_ids": [str]}``, the account's whole new order, to every user-events socket of the account. A ``PUT`` that changes nothing pushes nothing. Clients sort their cached list by it; an agent it does not name goes last.
* Stored in ``agents.sort_position`` (``PRAGMA user_version`` 27, Alembic ``0025``). It goes with the agent row.

Older clients ignore the event kind and never call the route; they list the agents in the server's order.

### Delta 2026-12-14: attention cleared user event

No version change: one additive agent→server ``user_event`` kind, relayed as one additive user-event kind.

A phone or a browser holds the ``ws/events`` socket of at most a few agents, but alerts for every agent of the account from the user-events channel ([Session attention user event](#session-attention-user-event)). Until now nothing on that channel said that an attention was over, so another computer's alert stayed after the user answered it there.

| Where | Change |
|-------|--------|
| Agent → server ``CH_CONTROL`` | ``{"type": "user_event", "kind": "session.attention_cleared", "payload": {"session_id": str}}`` |
| User-events channel | ``session.attention_cleared`` with ``{"session_id": str, "agent_id": str}`` |

* The agent sends it only for a session whose ``session.attention`` user event it sent before, once a ``session.updated`` shows that session without ``attention``, or a ``sessions.changed`` shows it without ``attention`` or no longer lists it (the session was removed). Then it forgets the session: one clear per announced attention. A change from one reason to another sends a new ``session.attention``, not a clear.
* The agent keeps the announced sessions across a tunnel reconnect. On each new tunnel it sends the clears for those whose attention ended, or whose session went, while no tunnel was up. An agent restart forgets them, so a clear can still be lost; the alert then stays, as before.
* The relay allows the kind for agents (``_AGENT_USER_EVENT_KINDS``). It drops one whose ``session_id`` is missing, empty or not a string (``agent_tunnel.user_event_dropped``, ``reason=malformed_payload``). Any other payload key is dropped; ``agent_id`` is stamped from the authenticated tunnel, never taken from the agent. It goes to every user-events socket of the owner and **never to APNs**: APNs cannot remove an alert it delivered without a Notification Service Extension.
* Clients remove the alert of that ``(agent_id, session_id)`` and ignore the event when they show none. Android and iOS skip it for the connected agent: that agent's own socket clears its alerts, and a clear from the other socket could arrive after the agent's next alert and remove it. On that socket a removed session sends no ``session.updated``, so Android and iOS also remove the alert of a session that the connected agent's ``sessions.changed`` no longer lists (compared with that agent's previous list). The web client skips no agent, so ``session.attention_cleared`` brings it the removal. Android cancels the notification (tag ``agent_id``); iOS removes the delivered alert whose ``session_id`` and ``agent_id`` match, so only while the app runs with a live user-events socket. Both forget their 5 s dedupe entries for the session, so its next alert rings. The web client closes the session's notification, drops an alert held for its request title, and invalidates that agent's session list, as for ``session.attention``.
* Compatibility: an old relay drops the kind with ``agent_tunnel.user_event_dropped`` (a warning only). Old clients ignore the unknown kind. An old agent never sends it; clients then clear only through the agent socket, as before.

### Delta 2026-12-14: the workspace of an Auto Scan worktree session

No version change: one additive session field. ``central_server`` is untouched.

| Where | Change |
|-------|--------|
| ``SessionResponse.worktree_workspace`` (REST list, ``sessions.changed``, ``session.updated``) | ``str \| null``. The workspace that owns the issue worktree an Auto Scan session runs in. ``null`` for every other session. Auto Scan starts its sessions without ``project_name``, and the worktree folder (``<worktrees_dir>/<workspace folder>/<slug>``) lies outside the workspace folder. |

* The sessions tree puts a session under ``project_name`` first, then under ``worktree_workspace``, then under the deepest workspace whose folder holds its ``cwd``, else under "Other folders".
* Only the grouping reads the field. Git menus and row labels still use ``project_name``, because the session does not run in the workspace folder.
* Older agents never send the field, so their Auto Scan worktree sessions stay under "Other folders".

### Delta 2026-12-21: Claude Code Mode in chat

No version change: one additive flag in ``capabilities.chat``, and one refusal removed. ``central_server`` is untouched.

| Where | Change |
|-------|--------|
| ``capabilities.chat.<kind>.code_mode`` | ``bool``. ``true`` when a chat session of that kind honours the ``code_mode`` launch option: ``claude``, ``opencode`` and ``pi``. A missing key reads as ``false``. |
| ``POST /api/sessions`` with ``ui: "chat"`` and ``claude_options.code_mode: true`` | Was ``422``. Now starts the chat in Code Mode. |
| ``POST /api/autoscan/start`` with ``ui: "chat"`` and ``claude_options.code_mode: true`` | Was ignored. Now each issue's chat runs in Code Mode. |

* Through the Agent SDK, Claude Code turns Code Mode on only from the launch's own settings. The environment and ``~/.claude/settings.json`` do not turn it on there. The agent sends ``{"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}`` in ``_meta.claudeCode.options.settings`` of ``session/new`` and ``session/load``, merged with its chat hooks. A ``0`` in the user's ``settings.json``, ``~/.claude.json`` or managed settings still wins.
* It needs Claude Code 2.1.332 or later on the PC: an older ``claude`` answers ``400`` with the Code Mode version message (for Auto Scan, before any issue is claimed).
* In these sessions the chat hooks carry ``"onFailure": "continue"``, as in the terminal. Claude Code asks no opt-in question in a chat.
* A load keeps a stored Claude session in the mode it started in. On Claude Code 2.1.332 or later (a version the agent can read), every Claude ``session/load`` of a stored session (Continue, fork, a restart after the first turn) carries the Code Mode env, and the chat hooks carry ``"onFailure": "continue"`` (a failed HTTP hook blocks nothing outside Code Mode). Claude Code never adds Code Mode to a session that started without it, and it drops Code Mode for good from a Code Mode session loaded without the env. A ``session/new`` (a new chat, New conversation) follows ``code_mode``.
* A fork copies a stored session through the Agent SDK, which leaves out Claude Code's own Code Mode entry. Without it, Claude Code runs the copy with the ordinary tools. So for a source in Code Mode, the agent adds that entry to the copy before the new chat loads it.
* Continue sends the toggle as it stands, as for Pi and OpenCode: with Code Mode on it also checks the version, and a New conversation in that chat starts in Code Mode.
* Clients send ``code_mode: true`` with ``ui: "chat"`` (new session, Continue, Auto Scan) only when ``capabilities.chat.claude.code_mode`` is ``true``, and show the Claude Code Mode toggle in the chat view only then. An old agent answers ``422`` to a session start and ignores the field in an Auto Scan start.

### Delta 2026-12-22: read-only shell commands and Send now in Copilot chats

No version change and no wire change between the clients and the agent. Only what the agent sends to ``copilot --acp`` changes.

| Chat | ``clientCapabilities._meta["github.com/copilot"]`` in ``initialize`` |
|---|---|
| Started by a user (new, Continue) | ``events`` (Delta 2026-11-21) and ``approveReadOnlyShellCommands: true`` |
| Started by Auto Scan | ``events`` only, with allow-all on or off |

* Copilot CLI 1.0.127+ asks before each shell command that only reads (``ls``, ``git status``), unless the client opts in with this key. The request has ``_meta["github.com/copilot"].readOnly: true`` and the options ``allow_once`` and ``reject_once``. With the key, Copilot runs these commands without a request, as its terminal does. Commands that write still ask. Measured on 1.0.129, also with ``--sandbox``.
* A restart of a chat sends the same ``_meta`` as its first start.
* Copilot reads the key once, in ``initialize``, and 1.0.129 repeats its value in the result's ``_meta``. Older versions ignore the key (measured on 1.0.106 and 1.0.126) and never ask for these commands.
* An Auto Scan runs unattended on issue text, and a read-only command can put secrets into the model context. So with allow-all off, its chats still ask. No client field sets this.
* Copilot CLI 1.0.125+ advertises ``_meta.steering``, so the state key ``steering`` is ``true`` and clients offer **Send now** (measured on 1.0.129):

| State of the chat | What **Send now** does |
|---|---|
| A running turn | ``_session/steering`` answers ``injected``. The turn goes on with the message. |
| ``background: "waiting"`` (an attached shell holds the prompt) | ``injected``. Copilot answers the message at once. The shell keeps running, and the prompt is not cancelled. |
| A turn Copilot started by itself | ``_session/steering`` would answer ``promptRequired``, so the message goes out as a ``session/prompt``. Copilot then cancels the command that runs, says "Info: Operation cancelled by user", and goes on with the message. |

## proto-v7 (superseded by proto-v8)

### Version constants and rollout order

Introduced: 2026-07-27 (CLA-153).

| Component | Setting |
|-----------|---------|
| Python support: both ``mobaide_agent`` and ``central_server`` | ``PROTOCOL_VERSION = 7``, ``SUPPORTED_PROTOCOL_VERSIONS = (6, 7)``, ``MIN_CLIENT_PROTOCOL_VERSION = 6`` |
| Android | ``APP_PROTOCOL_VERSION = 7`` — Android advanced to ``7`` with its client half (CLA-154) |
| iOS | ``APP_PROTOCOL_VERSION = 7`` — iOS advanced with its half (CLA-155) |

Old mobile builds remain accepted meanwhile.

> [!WARNING]
> **Deployment order matters**: a proto-v7 agent handshaking against a proto-v6-only relay is closed with ``4002``, so the central server must deploy before any agent rollout.
> Old (v6) agents keep connecting — the relay supports both versions — but cannot launch custom agent types (see the ``409`` gate below).

### Custom agent types overview

Change vs proto-v6: account-scoped **custom AI agent types** — a name + launch command registry on the central server, launched as plain terminal sessions with an **open session kind**.

The version is bumped because the kind vocabulary stops being a closed enum: clients must **preserve unknown ``kind`` strings verbatim** instead of coercing them to ``claude``, and a detectable version boundary is needed so the relay can refuse custom launches against old agents that would silently ignore the new fields and open a bare shell.

### Open session kind

**Open session kind**: ``kind`` (in ``session_to_wire_dict`` and every session list/event envelope) may now be the raw string ``custom_<12hex>`` (pattern ``^custom_[0-9a-f]{12}$``; the 12-hex id is the registry row id).

Built-in kinds are unchanged. The session wire dict also gains nullable ``kind_label`` — a snapshot of the type's display name taken at session creation, so lists render correctly after the type is renamed or deleted (null for built-in kinds).

### Custom-type session create

**Session create** (``POST /api/sessions`` proxied over ``CH_CONTROL``, and the equivalent ``create_session`` control message): the **existing ``cli`` discriminator** carries the custom kind — ``cli: "custom_<12hex>"``. Clients never send the command; the client-supplied ``command``/``env`` hints stay discarded exactly as on the Terminal path.

* The relay **strips** ``resolved_command`` / ``resolved_name`` from every client body on this route, then — for a valid custom ``cli`` — looks the id up in the caller's registry and **injects** the stored command + display name into the forwarded body.

  These two fields are therefore server-only: on the agent side a non-null value is always relay-authored (mobile clients have no path that reaches the agent's control channel with arbitrary JSON).

* Relay-side failures answer without forwarding: unknown/deleted id → ``404``; malformed ``custom_*`` id → ``400``; **live tunnel's** negotiated ``protocol_version`` ``< 7`` (or unset) → ``409`` with body ``{"agent_update_required": true, "detail": ...}``.

  Agent **offline** → the standard proxy ``503`` (the version gate applies only to a live tunnel — the relay never answers ``agent_update_required`` from a persisted handshake row, which overlapping tunnels can leave describing a different connection).

* Agent-side: a custom ``cli`` without ``resolved_command`` (agent-direct REST, or a pre-v7 relay) fails cleanly — ``400`` on the REST/proxy paths, ``session_create_failed`` on the control path — never a silent bare-shell downgrade. The agent-direct REST API always rejects custom kinds (``400``): it has no registry access.

* Spawn contract: POSIX ``[login_shell, "-l", "-c", command]`` with the stored command as **one argv element** (no interpolation, no quoting layer); Windows ``["cmd.exe", "/c", command]``, which the Windows PTY starts as ``cmd.exe /s /c "<command>"`` so cmd.exe reads the command as typed (a quoted program path such as ``"C:\Program Files\Tool\tool.exe" --flag`` works). The login shell resolves ``$SHELL`` → ``pw_shell`` → ``/bin/sh``, falling back to ``/bin/sh`` when the basename isn't a known POSIX shell (bash / zsh / sh / dash / ksh).

  Plain Terminal sessions use the same resolver. Custom sessions are plain-terminal semantics end to end: the ``worktree`` / ``branch_name`` toggle works unchanged, and there is no managed-CLI machinery (no options block, no attention hooks, no autoscan).

### Custom-type REST registry

The registry lives on the central server. It takes the dashboard/user JWT, non-admin.

| Route | Body | Result and notes |
|-------|------|------------------|
| ``GET /api/custom-agent-types`` | none | List. |
| ``POST /api/custom-agent-types`` | ``{"name", "command"}`` | ``201``. |
| ``PATCH /api/custom-agent-types/{id}`` | ``{"name"? , "command"?}`` | At least one field; provided-but-blank → ``422``; there is **no** empty-string-clears form — both attributes are mandatory. |
| ``DELETE /api/custom-agent-types/{id}`` | none | ``204`` (soft-delete). |

Validation:

* ``name``: 1–60 chars trimmed, unique per account case-insensitively. Only ASCII case folding applies (SQLite ``NOCASE``); non-ASCII characters compare byte-wise, so ``Ågent`` and ``ågent`` are distinct names.
* ``command``: 1–1000 chars trimmed.
* An embedded NUL byte in either field → ``422``.
* The per-account cap is **20** live types, enforced atomically → ``409``.
* A name conflict → ``409`` (distinct ``detail`` strings).
* Ownership violations and repeat deletes → ``403`` (same non-idempotent-DELETE caveat as shortcuts).

The row shape is ``{"id", "name", "command", "created_at", "updated_at"}``. ``command`` is returned to its owner (the editor needs it); only session-create requests never carry it.

### Custom-type user events

**New user-event kinds** (server-originated, same envelope as ``template.*`` / ``shortcut.*``): ``custom_type.created`` / ``custom_type.updated`` (full row) and ``custom_type.deleted`` ``{"id"}``.

Deleting a type also soft-deletes the owner's saved shortcuts whose ``kind`` equals ``custom_<id>`` **in the same transaction, with only the one ``custom_type.deleted`` event** — no companion ``shortcut.deleted`` events; Android and iOS purge their local shortcut caches for that kind on receipt (the web client removed its shortcuts UI and ignores the cascade).

Connect-time reconcile is the usual REST refresh (``GET /api/custom-agent-types``). Per-type shortcut scoping needs no server change: ``custom_<12hex>`` already satisfies the shortcuts ``KIND_PATTERN`` and the server stores kinds opaquely.

### First-pairing account event

**First-pairing account event** (additive, **no version bump**; neither ``envelope.py`` copy changes).

New user-event kind ``account.first_agent_paired`` ``{"agent_id"}``, broadcast once per account from ``_complete_pairing`` when the ``users.first_paired_at`` compare-and-set wins, and a new REST route ``GET /api/auth/me`` → ``{"user_id", "email", "role", "created_at", "scheduled_deletion_at"?, "first_paired_at"?}`` (dashboard/user JWT, any role).

The mobile apps log their Firebase ``agent_paired`` conversion exactly once per account — live off the event, or on the next user-events connect off the ``/me`` stamp (see docs/app-conversion-measurement.md).

Older clients ignore the kind (``else -> Unit`` / ``default: .none`` / ``{kind: 'ignored'}``); the web client mirrors both shapes and invalidates its agent list on the event.

### Agent self-uninstall

**Agent self-uninstall** (additive, **no version bump**; 2026-10-14). Removing an agent can now also make it uninstall itself from its host.

* Agent → relay ``auth`` carries ``capabilities: {"uninstall": true}`` when the build can do it (an installed release, or ``MOBAIDE_ENV=test``, which deletes nothing). The relay stores it as ``agents.supports_uninstall`` (rewritten on every handshake) and ``GET /api/agents`` returns it as ``supports_uninstall`` (default ``false``); clients offer the option only when it is ``true``.

* ``DELETE /api/agents/{agent_id}?uninstall=true`` (still ``204``) records an uninstall request — ``agent_uninstall_requests``, keyed by agent id + the credential hash, 30-day TTL, removed by the periodic token sweep — before the usual cascade delete.

* Live agent: the relay writes a ``CH_CONTROL`` ``{"type": "agent_uninstall"}`` envelope straight on the socket (not through the send queue, which the close tears down) and then closes ``4010`` with reason ``agent_uninstalled``. Paired mobiles still get ``4010`` ``admin_revoked``.

* Offline agent: when it next authenticates with the removed agent's credentials and a live request matches, the relay replies to ``auth`` with the text frame ``{"type": "agent_uninstall"}`` instead of ``auth_ok`` and closes ``4001`` ``Agent removed``. Delivery is idempotent, so the request stays until it expires.

* Older agents ignore the unknown control type and treat a non-``auth_ok`` reply as an ordinary auth failure, exactly as before.
* The agent side (disarm credentials, unregister the supervisor, delete the install, exit 0) is described in docs/deployment.md *Uninstalling the agent*.

### Protocol fixtures and the web client

**Since CLA-191 (WEB-04) the web client is a second consumer**: ``web/src/protocol/`` reads the same JSON off disk under Vitest, and ``protocol-integrity`` runs that suite on every PR.

Android reads every fixture file too (``DtoFixtureRegistry`` and a coverage gate in its tests), so a fixture edit must satisfy all arms — and note that Swift's ``Codable`` drops unknown keys on re-encode while the web client's ``z.looseObject`` preserves them, so an unknown-extra-key case added to a shared fixture would fail iOS. Web coverage is deliberately partial and declared in ``web/src/protocol/__fixtures__/coverage.ts``, which fails if a new fixture file is neither asserted nor assigned an owner.

### Delta 2026-11-27: fork a chat

Additive delta within proto-v7 (2026-11-27): **one chat state key, one optional agent item field, one chat command. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| State key `fork` | `{chat, at_answer}`. `chat` is `true` when the agent advertises `loadSession`, `sessionCapabilities.fork` and `sessionCapabilities.close`. `at_answer` is `true` whenever `chat` is. Claude Code and Codex read the fork point, so every finished answer can be one. For every other agent (OpenCode, Junie, Pi, Antigravity) the PC agent sends the fork with no point, so it copies the whole conversation, and only the latest finished answer is one (see `fork_point`). Until 2026-12-13 `at_answer` was `true` only for Claude Code and Codex. An older agent sends no key: clients offer no fork. |
| `agent` item field `fork_point` | `true` on the final answer of a finished turn while `fork.at_answer` is `true`: the last item of the turn's main flow (no thought, tool call or subagent card after it; a subagent's own tool calls do not count) with an ACP `messageId` (Claude Code and Codex; for an agent that copies the whole conversation no `messageId` is needed). Set when the turn ends with `end_turn` (not on a stopped or failed turn), and when a turn this chat did not send ends by itself (another app's turn on a shared Codex host when the thread goes `idle`, Claude Code's own turn after its Stop hook; not after Stop in Mobaide, `systemError`, a failed self turn or the cancel watchdog, and never on the answer that ended the turn before; a turn stopped in another app cannot be told apart); in a `session/load` replay, on the last answer before each user message (not before Claude Code's "[Request interrupted by user" marker) and at the end of the replay (not while another app runs a turn). A replay carries no stop reason: after a reload, the answer of a stopped Codex turn or of a failed turn can be a fork point. A Restart that cannot reload the conversation drops every `fork_point`. For an agent that copies the whole conversation, at most one item has `fork_point`: the answer of the latest turn, by the same rules (in a replay, only at its end). It moves to the next answer when that turn ends this way, and it is dropped when a turn starts (also another app's), so a stopped or failed last turn leaves none. Absent = `false`. |
| `'c'` command `fork` | `item_id?`. Without `item_id`: a copy of the whole conversation. With it: the conversation up to that answer (an `agent` item with `fork_point`). For an agent that copies the whole conversation, the PC agent checks that the item still ends the latest turn and then sends the whole-chat fork. `data: {session_id, session}`, `session` being the new session's row as `sessions.changed` sends it, so a client can open it before its list has it. |

* The PC agent sends `session/fork` (unstable ACP) with `cwd`, `mcpServers: []` and the chat's `additionalDirectories`. For an answer of Claude Code or Codex it adds `_meta.jetbrains.air.fork: {version: 1, messageId, messageFingerprint: "sha256:<hex of the item text>", messageOccurrence}`, the JetBrains (AIR) field both pinned adapters read: claude-agent-acp keeps the transcript up to that message, codex-acp up to the end of the turn that holds it. `messageOccurrence` counts the agent messages with the same text up to this one (1-based); the adapters use it with the fingerprint when the id does not match. The fork point code is in `mobaide/acp/fork.py`: clients name Mobaide item ids only, so a later move to ACP session cursors changes no client.
* Claude Code chats send it on the chat's own connection, then `session/close` of the new ACP session there: claude-agent-acp starts the fork it makes, and two processes must not write one conversation. Codex chats send it from a new adapter process that exits once the fork is made: Codex keeps every thread its app-server opened locked to that process until it exits (`session/close` does not release it), so a fork made on the chat's own connection could not open anywhere else ("thread … already has an active writer"). Live Codex chats join the shared app-server from that process too. Then a new chat session opens the fork with `session/load`, as Continue a session does: the same kind, workspace, folder (a worktree too, never a new one), extra folders and options, the source's config values in use (required ones stay required), no trust question.
* Refused: "Wait for the turn to end, or stop it, then fork the chat." while a turn runs (also another app's), "Wait for the chat to start, then try again." while it starts, "The agent is not running. Use Restart to start it again." in `error`, "Send a message first: there is nothing to fork yet." for an empty chat, "This answer can no longer be used as a fork point. Pick the last answer of a finished turn." for an unknown item, one without `fork_point`, or an agent error `-32602` for the point. A fork in flight refuses a second one and `new_conversation`; a `prompt` meanwhile queues. After 20 s the command fails ("The agent did not make the fork in time. A copy may still appear in Continue a session in New session."); the PC agent still waits for that fork and closes its copy, and refuses a new fork until it ends. When the new chat cannot open, the error says the copy is saved and Continue a session opens it.
* The new chat's title starts with "Fork: " (also titles the agent sends), so the sessions list tells it apart from its source even when it cuts a long title; `new_conversation` in it drops the prefix.
* The new chat compares its replay with the chosen answer (Claude Code and Codex): when the last replayed `agent` text differs, it adds a `warning` notice "The fork may hold more of the conversation than you chose".
* Files on the PC are not rewound: both chats work in the same folder.
* Clients show **Fork from here** on an `agent` item with `fork_point` while `fork.at_answer` is `true`, and **Fork chat** in the chat menu while `fork.chat` is `true`. Both are enabled only while `status` is `ready` (Fork chat also needs a `user` or `agent` item). Each asks first, shows "Forking the chat…" in the status line while the command runs, then opens the new session and makes it the last-used one. Older clients ignore the key and the field, and never send the command.

### Delta 2026-11-27: file mentions in chat

Additive delta within proto-v7 (2026-11-27): **one agent route, one optional `prompt` field, one `prompt_caps` key. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `GET /api/sessions/{session_id}/files?q=&limit=` | `SessionFilesResponse` `{entries: [{path, dir}], truncated}`: files and folders of the session's own folder that match `q`, best first. `limit` 1–50 (default 20; values out of range are clamped). `404` unknown session or missing folder, `403` unreadable folder, `503` no answer within 4 s, `422` a `limit` that is not an integer. |
| `'c'` command `prompt` | Optional `mentions`: paths relative to the session folder that the text names with `@`. |
| State key `prompt_caps` | Gains `mentions: true`: `prompt` takes `mentions` and the route above exists. Missing means `false`. |

* Why a state key and not `GET /api/version`: `capabilities.chat` maps agent kinds to their flags, so a boolean there would read as a kind.
* Listing: `path` is relative to the session's spawn folder (workspace root or worktree), with `/` separators on every host; a folder has no trailing `/`. The client never sends a path. In a git work tree the agent runs `git -c core.fsmonitor=false ls-files -z --cached --others --exclude-standard` (`.gitignore` honoured; 10 s and 8 MiB caps) and lists a nested repository as a folder. The 10 s are not bound to the 4 s reply: a listing that outlives its reply (`503`) still fills the cache, so a slow first git call never falls back to a list that shows ignored files. Outside a git work tree, without git, or when git fails or names nothing in 10 s, the agent lists with a breadth-first walk that skips dot folders, `node_modules` and `__pycache__` and stops after 1 s. Both stop at 40 000 entries. The parent folders of each listed file are entries with `dir: true`. `truncated: true` when a cap stopped the listing. A listing is kept per folder for 30 s. Each entry an answer returns is checked on disk first: one that no longer exists (a tracked file deleted from the work tree, or one removed since the listing) or that a symlink leads out of the folder is left out, by the same rule as `mentions`.
* Ranking happens on the agent, so every client shows the same order. No query: shallow paths first, dot names last, then by name. A query (case-insensitive; on a Windows agent `\` is read as `/`): name prefix, name substring, path prefix, path substring, then the query's characters in order anywhere in the path; shorter paths win ties.
* Over the relay the route runs aside from the tunnel reader (at most 8 in flight, then `503`).
* `mentions`: a list, or the prompt fails with "Invalid mentions". Only the first 10 entries are checked, duplicates once. Each must be a relative path inside the session folder that exists once symlinks are resolved; a trailing `/` is allowed. A Windows agent reads `\` as `/`; elsewhere `\` is part of a file name. An absolute path, a `..` part, a symlink that leads out of the folder or a missing path is dropped silently: the text still names it.
* Each kept mention goes to the agent as an ACP `resource_link` after the text and images: `uri` the `file://` URI of the path under the session folder as the agent was given it (`file:///C:/…` on Windows; a folder's URI ends with `/`), `name` its last part, `title` the relative path, `mimeType` guessed from a file's extension but only a `text/*` or `image/*` type, `application/pdf` or `application/json` (none for a folder or another type: the host's table calls `.ts` `video/mp2t`). Queued sends, **Send now** (both steering styles), the resend after a sign-in and the resend after a reload keep the links. A per-agent launch switch can turn the links off; that agent gets the `@path` text only.
* The `user` item gains one attachment `{kind: "file", name}` per kept mention, `name` the relative path (a folder ends with `/`). On `session/load`, a replayed user text that ends with `[@name](file://…)` links (how Claude Code, Codex and the Pi bridge keep a link) or `[Resource link: file://…]` (GitHub Copilot) shows them as file attachments instead (at most 20 per text), named by the path relative to the session folder when it lies inside it (a folder ends with `/`). A replayed `resource_link` block (Antigravity, OpenCode) is named the same way.
* Pi has no resource links: the bridge adds one `[@name](uri)` line per link to the message text.
* Clients offer suggestions only while `prompt_caps.mentions` is `true`. When the token at the cursor starts with `@` (at the start of the text or after whitespace), they ask with `q` = the text after the `@` up to the cursor, 150 ms after the last change, and show the answer in the suggestion list. A pick replaces the token with `@path `; a folder with `@path/` and no space, so the list goes on inside it. A path picked before counts as one token even when it has spaces (`@my docs/`), so the list also goes on inside such a folder and a later pick replaces the whole path. On send, `mentions` holds the picked paths whose `@path` token is still in the text; at each `@` only the longest picked path that ends there counts, so `@notes.txt backup` does not also send a `notes.txt` it replaced. A failed request shows no list. Older clients send no `mentions`; an older agent ignores the field and advertises no flag.

### Delta 2026-11-27: answer a chat permission from the notification

Additive delta within proto-v7 (2026-11-27): **one session field, one agent route, two user-event fields and one APNs category. No version bump.**

| Where | Change |
|-------|--------|
| Session wire dict `attention_request` | `{id, title, tool_kind, choices}` or `null`. Set only on a chat session whose `attention` is `awaiting_permission`, while exactly one request is open (no sign-in request either) and that request: is a `permission` request with a `tool_call_id`; is not a decision (Cursor's plan card) and not a mode switch (tool kind `switch_mode`, such as Claude's plan approval); has a standard ACP kind on every option the agent sent; and has exactly one `allow_once` and one `reject_once` option. `title` is one line, at most 120 characters. `tool_kind` is the ACP tool kind. `choices` is `["allow_once", "reject_once"]`. |
| `POST /api/sessions/{session_id}/chat/respond` | Body `{request_id, choice}`; `choice` is `allow_once` or `reject_once`. Answers the request with its single option of that kind, as the `respond` command does (the first answer wins). `200 {answered: true}`; `404` no such chat session; `409` the request is not pending (answered, cancelled or an old id); `422` an invalid body, or a request a notification cannot answer (a form, the folder trust, a plan decision, or options that break the rules above). It answers by id, so it also works while a second request is open. Mobile clients reach it through `/proxy/{agent_id}/…`; the relay has no new route. |
| Slim `session.attention` user event | Optional `request_id` and `request_tool_kind`, copied from `attention_request`. **Never the request title**: it can hold the command, and the APNs alert is built from this payload. The server relays `request_id` only when it matches `[A-Za-z0-9._:-]{1,64}` and `request_tool_kind` only when it matches `[a-z_]{1,32}`. |
| APNs payload | For an `awaiting_permission` event with a `request_id`: `aps.category = "CHAT_PERMISSION"` and a custom `request_id` key. The body names the kind of action: `<label> wants to run a command` (`execute`), `wants to edit files` (`edit`), `wants to delete files`, `wants to move files`, `wants to read files`, `wants to search files`, `wants to fetch from the web` (`fetch`). Any other kind keeps `<label> is waiting for your approval`. Without a `request_id` the payload is unchanged. |
| Chat request ids | `r:<n>:<6 hex>`. The random part makes sure that an old notification action never names a later request, also after the agent restarts. Clients treat ids as opaque. |

* Attention: while the session stays `awaiting_permission`, a change of the request that `attention_request` names raises `session.attention` again. The new alert replaces the old one (the collapse key is the session id), so a second request gets its own alert after the first one is answered. A change to `null` (a second request opened) publishes only `session.updated`. Clients keep an alert they already show: its actions still answer the request it named, by id (`409` once that request is gone).
* Android and iOS add **Allow** and **Deny** to the alert when `attention_request` is set and its `choices` hold both values. The local alert body is the kind phrase above, then the request title on a second line. Allow needs an unlocked device: iOS `.authenticationRequired`; Android sets `setAuthenticationRequired` (12+), and its receiver also refuses Allow while the device is locked on every version (the flag holds only for a tap in the shade) and posts the alert again with "Unlock your phone first, then tap Allow." On Android 12+ the receiver first waits up to 2 s for the keyguard to go away, so Allow from the lock screen works after the system unlock. An Android alert from an agent that is no longer the connected one answers nothing and says so. Deny works on the lock screen and on a paired Apple Watch. Both answer in the background. On success the alert goes away; on failure the app replaces it with "Could not answer" and the reason ("The request was already answered" for `409`). Neither removes nor replaces a newer alert of the same session (the next request's). iOS registers the `CHAT_PERMISSION` category at launch; for an APNs alert from another agent of the account it mints a token for that agent with `POST /api/agents/{agent_id}/token` and does not keep it.
* Web: a page `Notification` cannot carry actions (a browser constraint), so the web alert has none. Its body adds the request title when the tab's cached session row names the same request. If the row has not arrived yet, the alert waits up to 750 ms for it.
* Compatibility: an old agent sends no `attention_request`, an old server drops the two user-event fields, and an old app ignores the category. Each gives the plain alert.
* Golden fixture: `dto/agent/SessionResponse.json` case `chat_attention_request`.

### Delta 2026-11-27: suggested next prompt in chat

Additive delta within proto-v7 (2026-11-27): **one chat state key. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| State key `prompt_suggestions` | `[{text}]`, most likely first, at most 3, each `text` at most 2 000 characters. `[]` when there is none. |

* ACP: the agent advertises `clientCapabilities.session.promptSuggestions: {}` to every chat agent (unstable ACP "Prompt suggestions"). The stored-session catalog still sends `{}`. An agent that adopts it sends `session/update` `prompt_suggestions_update` with `suggestions: [{prompt: ContentBlock[]}]`; each update replaces the list. `claude-agent-acp` 0.109.0 or later sends one suggestion after a turn (not after the first turn of a session, not in plan mode, not after an API error).
* The agent keeps a suggestion only when all its blocks are text; it joins and trims them and skips a blank one. A malformed update is ignored. A non-empty list that comes while the chat starts or loads is ignored. No timeline item, no attention, no self turn (`wake.py` `CONTENT_UPDATES` does not list it), and `status` does not change.
* The agent clears the key when it dispatches a prompt, when a steer is injected, when a turn from another app or the agent's own wake starts, when the agent process starts (`restart`, the restart after a sign-in, `new_conversation`, `/clear`, `session/load`) and on an agent exit.
* The user's off switch on the PC wins: Claude Code ANDs the adapter's SDK option with `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION` or the `promptSuggestionEnabled` setting.
* Clients show the first suggestion as one chip above the composer, only while the composer has no text and no images, `status` is `ready`, no request card shows, the session is live and slash suggestions are not open. A tap fills the composer with the full text and focuses it. **It never sends**: a suggestion is model output and can carry injected text. The chip does not come back for the same text after the user typed or cleared the composer. Older clients ignore the key.

### Delta 2026-11-27: Send now in Antigravity chats

Behaviour delta within proto-v7 (2026-11-27): **no wire change, no version bump; `central_server` and the clients are untouched.**

The state key `steering` (Delta 2026-11-08) is now also `true` for an agent that steers a running turn by a second `session/prompt`, though its `initialize` has no `_meta.steering`. Only Antigravity (`agy acp`) does so. An agent that advertises `_meta.steering` keeps `_session/steering`.

* `steer` during an Antigravity turn sends the queued message as a second `session/prompt`. `agy` answers the running prompt `end_turn` at once and goes on with the same reply under the new prompt. The PC agent ignores that first answer: the reply item stays open, open requests stay open, `status` stays `running`, `turn_started_at` stays, and `turn_finished` fires once, at the real end. `data: {steered: true}`; the message leaves the queue and shows as a `user` item.
* `agy` refuses the prompt while the turn waits for a permission or a question answer. `steer` then fails with "Answer the open request first, then send the message" (or the agent's error), and the message stays in the queue. The turn goes on.
* `{steered: false}` when the turn's prompt is not sent yet, after Stop, or while another message is being handed over: the message runs next from the queue.
* `cancel` after a handover sends `session/cancel` as usual; the new prompt answers `cancelled`.

### Delta 2026-11-25: subagent cards in chat

Additive delta within proto-v7 (2026-11-25): **one chat item type, one optional tool item field, one chat command. No version bump; `central_server` is untouched.**

Claude (`claude-agent-acp`), Codex (`codex-acp`) and Cursor (`cursor-agent acp`) chats now declare `clientCapabilities.subagents: {}` in `initialize` (ACP Subagents RFD, stable in ACP v1 since 2026-11-20). The agent then reports each subagent as a child session: Claude and Codex with `subagent_update` and `session_message`, Cursor with the earlier draft `subagent_spawned` and `subagent_state_update`. The other agents' `initialize` is unchanged.

| Where | Change |
|-------|--------|
| Item type `subagent` | Id `sa:<child session id>`. Fields: `subagent_id`, `parent_subagent_id` (the subagent that started it, or `null`), `title` (never empty: the agent's title, else its role, else "Subagent"), `description` (the role, or `null` when it is the title), `task` (the prompt the parent sent, or `null`; ≤ 32 KB), `state` (`running`, `requires_action`, `idle`, `unknown`), `stop_reason` (only with `idle`: `end_turn`, `cancelled`, `error`, `max_tokens`, … or `null`), `result` (the subagent's answer, or `null`; ≤ 64 KB), `can_cancel`, `plan` (its checklist, plan entries as in the state key `plan`). Upserted on each change. |
| Tool item field `subagent_id` | Optional. The subagent that owns the tool call. Its id is `<child session id>:<tool call id>` and its `title` starts with `"<subagent title>: "`. On Cursor, a tool call of the main agent that launched a subagent carries that subagent's id (its own id is not namespaced); a subagent's tool call that launched a nested subagent keeps its own subagent's id. |
| `'c'` command `cancel_subagent` | `subagent_id`. Sends `session/cancel` with the child session id: only that subagent stops, the parent's turn goes on. `data: {cancelled: true}`. Refused with "Unknown subagent", "This subagent cannot be stopped" (`can_cancel` is false) or "The agent is not running". The subagent's `idle` / `cancelled` update confirms it. |

* Clients show a `subagent` item as a card: title, state, task, the tool items with its `subagent_id` (inside the card, not in the main flow; the title prefix is cut), the checklist progress, the result, and **Stop** while `can_cancel`. State labels: `running` Running, `requires_action` Needs you, `idle` Done (`cancelled`: Stopped; `error`: Failed), `unknown` none. A card nested under another subagent (`parent_subagent_id`) is shown inside that card.
* Of a subagent's own updates, the agent keeps its tool calls, its checklist (never the chat's `plan` state: a subagent's TodoWrite no longer replaces the plan chip), its own subagents and its messages. Its message text is not shown. The task and the answer come as `session_message` (Claude, and Codex since codex-acp 2.13.0). Codex CLI 0.167 stores a delegation's text encrypted, so codex-acp sends the task message with no `content` and the card has no `task`; the answer still comes. A second message to a subagent that runs (`running`, `requires_action`) is a follow-up: the card keeps its `task`, checklist and `result`. A new task for an `idle` subagent, or one that runs again, replaces `task` and clears `result` and the checklist. When no answer comes as a `session_message`, `result` is its last message (older Codex adapters) or, on Cursor, the output of the tool call that launched it (the main agent's or its parent subagent's), once it ends. The agent keeps at most 500 subagents per chat and drops the oldest idle one first.
* Requests (`session/request_permission`, `elicitation/create`) from a subagent's session get `tool_call_id` `<child id>:<tool call id>`, so the card attaches to that subagent's tool item; auto-approve applies as for the parent. A request that names an unannounced session gets `-32602`. A subagent's open requests stay open until it reports `idle`: also when the parent's turn ends or is cancelled while the subagent goes on (Claude's background subagents), as the ACP v1 subagents page requires.
* `can_cancel` is true only while the subagent runs and the agent grants `capabilities.cancel`: live Claude subagents, Codex subagents while their turn can be interrupted, never Cursor's. A replayed subagent (`session/load`, Continue) never offers Stop, and one the replay leaves running reads `unknown` at the `session/load` reply, until the agent reports its current state after it.
* `cancel` (the turn's Stop) leaves the subagents' tool calls alone; a subagent that ends as `cancelled` or `error` ends its running tool calls as `cancelled` or `failed`. Restart, New conversation, `/clear` and an agent exit end every card: `running` turns `unknown`, and Stop goes away.
* `background`: Claude keeps its hook-driven value. For Codex (no hooks), a subagent still running after the prompt's answer sets `background: "working"` until it ends. A Cursor prompt waits for its background subagents and includes their results in the same turn, so `status` stays `running` and `turn_finished` fires once, after them; Stop ends the prompt and its subagents.
* Older clients skip the `subagent` item and ignore `subagent_id`: they still show the subagent's tool calls as flat tool cards, with its title before the tool title. They no longer see Claude's Agent/Task tool call, which the adapter replaces with the subagent session.
* Claude's subagent replay after `session/load` needs `claude-agent-acp` 0.109.1 or later.

### Delta 2026-11-25: Codex Auto review

Additive delta within proto-v7 (2026-11-25, Codex Auto review — agent, web, Android and iOS): **one boolean in `codex_options` and one capability key. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `codex_options.auto_review` | `bool`, default `false`, on `POST /api/sessions`, `POST /api/autoscan/start`, workspace `auto_scan.codex_options` and template `settings.codex_options`. Terminal: `codex --approve-for-me` in place of `--sandbox` and `--ask-for-approval` (the flag sets the workspace-write sandbox and the `on-request` policy itself, and a Codex reviewer agent answers each approval request). Chat: the codex-acp mode `agent` (Auto review). Needs Codex 0.147.0 or later. |
| `capabilities.cli.codex.auto_review` | `true` on `GET /api/version` (both transports). Clients show the **Auto review** preset only when the key is `true`. |

* `auto_review` together with `full_auto` answers `422`.
* A start with `auto_review` on a Codex older than 0.147.0 answers `400` ("Auto review needs Codex 0.147.0 or later. This PC has X: run `codex update` there, or pick another preset."), before a worktree is created. An Auto Scan start checks it before any issue is claimed. A version that cannot be read does not block the start.
* Clients send `sandbox: "workspace-write"` and `approval: "on-request"` with `auto_review: true`, so an older agent, which drops the unknown field, asks a person instead of failing or bypassing the sandbox. Old clients send no `auto_review`: nothing changes.
* On a denial, Codex takes a safer path or stops and asks the user, so an Auto Scan session with Auto review can still wait for a person. Every reviewer call uses Codex usage.
* Golden fixtures: `auto_review` in `CodexOptionsModel.json` and the `cli_feature_flags` case in `VersionInfoResponse.json`.

### Delta 2026-11-23: keep the computer awake

Additive delta within proto-v7 (2026-11-23, keep awake — agent, web, Android and iOS): **two REST routes, one capability key and one agent event. No version bump; `central_server` is untouched (it already forwards `PUT`).**

An opt-in setting per agent (default off) stops the agent's computer from going to sleep while it is idle, so its sessions stay reachable from a phone. The screen can still turn off, except on a Windows laptop with Modern Standby on battery. Closing a laptop lid still puts the laptop to sleep.

* `capabilities.agent_settings` is `{"keep_awake": true}` on `GET /api/version` (both transports). Clients show the setting only when the key is `true`.
* `GET /api/agent/settings` → `AgentSettingsResponse {"keep_awake": {"enabled", "state", "message"}}`. Every key is always present.
  * `enabled`: the stored choice.
  * `message`: `null`, or text for the user. With `active` it is a note on how the computer stays awake, which clients show under the switch as plain text, not as an error. Today only a Windows laptop with Modern Standby sends one: its screen stays on while it runs on battery.
  * `state` is an open vocabulary. A client reads a value it does not know as "not active" and shows `message`.

  | `state` | Meaning |
  |---|---|
  | `off` | The choice is off. |
  | `active` | The computer stays awake now. `message` is `null` or a note. |
  | `failed` | The choice is on, but the OS refused. `message` says why. |
  | `unsupported` | This computer has no way to stay awake, whatever the choice (for example, an agent inside WSL). `message` says why. Clients disable the switch. |

* `PUT /api/agent/settings/keep_awake` `{"enabled": bool}` (strict bool) → the full `AgentSettingsResponse`. The agent stores the choice in `<state dir>/agent_settings.json` and applies it before it answers, with no restart. A failure to apply is a `200` with `state: "failed"`, not an error. `500 storage_error` when the file cannot be written (then nothing changes); `422` validation. Both transports answer identically. The relay runs these routes off the tunnel reader.
* The agent event `agent_settings.changed` carries the full `AgentSettingsResponse`. The agent publishes it after every `PUT`, when a lock ends or comes back by itself (Linux), and as a snapshot on every events-channel connect (direct `/ws/events` and the relay's events snapshot).
* At start, the agent applies the stored choice again. It does this first, in the background, so boot does not wait for it.
* An update restart leaves a gap before the new process holds its own lock. The old process covers it, first thing in its shutdown: for 120 s on macOS and Linux, for one sleep timeout on Windows:
  * macOS: `caffeinate -i -t 120`, in a session of its own so launchd does not stop it.
  * Windows: `SetThreadExecutionState(ES_SYSTEM_REQUIRED)` once, which resets the idle timer. While the agent holds a display request, it adds `ES_DISPLAY_REQUIRED`, so the screen also stays on for one screen timeout.
  * Linux: each held lock again, with `sleep 120` as the holder, through `systemd-run --user`. systemd stops every process of the agent's unit, so this needs the user's own service manager (a desktop login has one).
* How each OS stays awake. The OS releases each lock when the agent process ends, also after a crash:
  * macOS: an IOKit `PreventUserIdleSystemSleep` assertion (`pmset -g assertions` lists it).
  * Windows: a `PowerRequestSystemRequired` power request (`powercfg /requests` lists it). On a Modern Standby laptop (`AoAc` and a system battery in `SYSTEM_POWER_CAPABILITIES`), Windows ends that request on battery 5 minutes after the sleep timeout. So there the agent reads `GetSystemPowerStatus` at once and every 30 s, and while the laptop runs on battery it also holds `PowerRequestDisplayRequired` on the same request. When it takes it, it resets the idle timers once (`ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED`), so a screen that already turned off turns on again. A display request also stops the screen from locking by itself.
  * Linux: `systemd-inhibit --what=sleep --mode=block`. When polkit refuses `sleep` (it does for a system service outside a login session), the agent takes `--what=idle` instead. `sleep` blocks suspend on every desktop and leaves the screen lock alone. KDE reads an `idle` lock only as "keep the screen on", so its automatic suspend ignores it. polkit grants `sleep` to a process outside a login session while its user has a graphical session (the `DISPLAY=` session in `/run/systemd/users/<uid>`). So while it holds `idle`, the agent checks that file each minute, tries `sleep` once for each new graphical session and, when it gets it, drops the `idle` lock. GNOME's automatic suspend ignores logind's idle lock, so the agent also runs `gnome-session-inhibit --inhibit suspend` on the user's session bus when that bus exists. Each lock is a child process that holds a pipe from the agent, so it ends with the agent. While the setting is on, the agent tries a missing lock again every minute: a desktop login after the agent started also gets its lock. `gnome-session-inhibit` keeps running after a log-out, but its lock ended with the session. So each minute the agent also checks the session bus socket and the session manager process that the lock belongs to (its pid from `busctl`, its start time from `/proc/<pid>/stat`). When either is gone, it ends that holder and takes the lock again in the new session. Each lock process runs in a process session of its own (setsid), so polkit never asks for a password on the terminal an agent was started from. `state` is `active` when at least one lock is held.
* Golden fixtures: `AgentSettingsResponse.json` (also the event payload) and `KeepAwakeSettingsRequest.json`; the `agent_settings_capability` case in `VersionInfoResponse.json`.

### Delta 2026-11-23: activity from OSC 7501

Additive delta within proto-v7 (2026-11-23): **the session `activity` (Delta 2026-11-11) now also comes from OSC 7501 reports. No version bump; no wire shape changes; the clients are untouched.**

* Every terminal session that listens to OSC 7501 (Delta 2026-11-10: all terminal sessions except Claude Code, Auto Scan and Junie with hooks) sets `activity` from each report at once, with no quiet window: `state=working` → `working`; `idle`, `done`, `error` and `clear` → `idle`; `blocked` keeps the current value, because `awaiting_permission` already shows that the turn waits for the user.
* So Codex, Antigravity (`AGY_CLI_OSC7501=on`), OpenCode 2, GitHub Copilot and Pi terminal sessions show "Working" while a turn runs. A session whose program writes no report (Cursor, a plain shell) keeps `null`.
* Attention alerts and their timing do not change. Claude Code, Auto Scan, Junie with hooks and chat sessions do not change.

### Delta 2026-11-22: cloud voice input

Additive delta within proto-v7 (2026-11-22, cloud voice input — central server, web, Android and iOS): **six REST routes and one user event on the central server. No version bump; the agent is untouched.**

A user can dictate without a speech model on the computer. The client uploads the recording to the central server, and the central server has a hosted speech service turn it into text. The agent's on-computer voice input (delta 2026-10-14) stays, and the user chooses per agent which one transcribes.

All routes take the user token (`Authorization: Bearer`, the same token as `/api/agents`). A server from before this delta answers `404`; a client reads that as "not offered". The feature is on only when the server's configuration names a speech service (docs/deployment.md, *Cloud voice input*).

#### Cloud voice status

`GET /api/voice/cloud` → `CloudVoiceStatus {"state", "limits": {"sample_rate", "max_seconds", "max_chunk_bytes"}, "usage": {"used_seconds", "limit_seconds", "resets_at"}, "engines": {"<agent_id>": "cloud" | "local"}}`, every key always present. `usage.limit_seconds` is `0` when the server sets no daily limit for an account (the default); clients then show no daily allowance and no "Used today" row.

| `state` | Meaning |
|---|---|
| `off` | Not offered to this account: the feature is off, or the account is not in the rollout. Clients behave as before this delta. |
| `ready` | A dictation can start. |
| `unavailable` | The speech service does not answer, or the limit for all users is used up. Clients say so and offer on-computer voice. |
| `limit_reached` | The caller used today's allowance (`usage.limit_seconds`, counted per UTC day). It is back at `usage.resets_at`. |

`state` is an open vocabulary: a client reads a value it does not know as `off`. `limits` has the role of `capabilities.voice` for cloud dictations. `engines` holds the caller's choice per agent; an agent without an entry has no choice yet, and a value a client does not know reads as no choice.

When the last answer of the speech service is older than five minutes, this route asks it again (one small request, at most one at a time) and waits up to 2 s for the answer. After that it answers from the last known state.

#### Voice engine choice

`PUT /api/voice/cloud/engines/{agent_id}` `{"engine": "cloud" | "local"}` → the full `CloudVoiceStatus`. It stores where that agent's dictations are transcribed, for every device of the account. `404 agent_not_found` when the agent is not the caller's; `403 cloud_disabled` for `cloud` while cloud voice input is not offered.

A change publishes the user event `cloud_voice.changed` `{"engines": {…}}` (the whole map) on `/ws/user-events`. Clients refresh their status on it.

How a client resolves an agent:

1. `state` is `off` or unknown: on-computer voice, as before.
2. The agent has an entry in `engines`: that engine.
3. No entry, and the agent's own voice input is enabled (`VoiceStatusResponse.enabled`): on-computer voice.
4. Otherwise the first mic tap opens a chooser. Cloud is preselected there, and nothing is recorded before the user confirms.

Because cloud voice input needs nothing from the agent, the mic is also shown for an agent without `capabilities.voice`.

#### Cloud dictation

The four routes mirror the agent's dictation routes (delta 2026-10-14) body for body, so a client uploads to either with the same code:

1. **Open.** `POST /api/voice/cloud/dictations` → `{"dictation_id", "sample_rate", "max_seconds", "max_chunk_bytes"}`. An account has one open dictation: a new one replaces the previous one.
2. **Upload audio.** `POST /api/voice/cloud/dictations/{id}/audio` `{"seq", "pcm16_b64"}` → `{"seq", "duration_ms"}`. Same rules as on the agent: 16 kHz mono little-endian PCM16, `seq` from 0, one request in flight, a repeated `seq` is acknowledged without being appended again.
3. **Finish.** `POST /api/voice/cloud/dictations/{id}/finish` `{"last_seq"}` → `{"dictation_id", "state", "text", "duration_ms"}`. `state` is `done` or `transcribing` (call again; the server waits about 20 s per call for the text). A recording with no speech answers `done` with an empty `text` and is not sent to the speech service.
4. **Abort.** `DELETE /api/voice/cloud/dictations/{id}` (204, idempotent).

A failed `finish` keeps the audio on the server, so calling `finish` again tries the speech service again. The server spaces these attempts (2, 4, 8, then 16 s): a `finish` that comes sooner gets the previous refusal again. A finished result is kept for 2 minutes. An open dictation expires after 60 s without a request, or 5 minutes after it was opened.

Refusals use the agent's envelope `{"detail": {"code", "message", …}}` and never `401`:

| Status and code | When |
|---|---|
| `403 cloud_disabled` | Cloud voice input is not offered to this account. |
| `503 cloud_unavailable` | The speech service does not answer, or it refused this recording. Checked when a dictation opens (so the user learns it after a few words, not after the whole recording) and when it finishes. The client keeps the audio and offers Retry. |
| `429 cloud_limit_reached` | Today's allowance is used up; `resets_at` says when it is back. A dictation that was already open may still finish. |
| `503 voice_busy` | Too many requests at once, or more than 30 dictations in a minute. Clients retry it by themselves, with backoff, as they do for the relay's `503 voice_busy`. |
| `404 dictation_not_found`, `409 seq_gap` (`expected_seq`), `409 dictation_finished`, `409 too_long` (`max_seconds`), `413 chunk_too_large`, `422 bad_audio` | As on the agent. |

Cloud transcripts skip the transcript cleanup (delta 2026-11-03): the speech service already returns clean text. The central server keeps the audio in memory only, until the speech service has answered, and stores neither audio nor text; it stores the seconds of audio per account and day for the limits. The seconds are counted when the recording is sent, and given back only when the speech service refuses it or cannot be reached, so an aborted `finish` and a request that is not answered in time still count. `central_server/legal/privacy.md` says what the speech service keeps.

#### Cloud voice golden fixtures

`tests/protocol_fixtures/dto/central/CloudVoiceStatus.json` and `CloudVoiceChangedPayload.json`. The dictation bodies are the agent's (`VoiceDictation*.json`).

### Delta 2026-11-21: delete a stored chat session

Additive delta within proto-v7 (2026-11-21): **one route, one response field. No version bump; `central_server` is untouched (it already forwards `DELETE`).**

| Where | Change |
|-------|--------|
| `GET /api/chat/{kind}/sessions` | `ChatStoredSessionsResponse` gains `can_delete` (bool, default `false`): the agent advertises ACP `sessionCapabilities.delete`. A missing field (older agent) means `false`. |
| `DELETE /api/chat/{kind}/sessions/{session_id}` | New. Sends ACP `session/delete` and answers `204`. |

* Clients show Delete only on a page with `can_delete: true`, and only for a row without `open_session_id` and without `open_elsewhere`. They ask for confirmation first. On `204` they remove the row locally and do not reload page 1, so the cursor stays valid. On an error they show `detail` and keep the row.
* The agent picks a soft or a hard delete. Claude Code removes the transcript, also from its terminal history, and this is permanent. Codex moves the thread to its archive.
* Errors carry `{"detail"}`: `400` invalid id (same rule as `chat_resume_id`), `404` no chat agent of that kind, `409` the agent cannot delete, or a Mobaide chat has the session open, or another app on the PC has it open (presence lock, Antigravity only), `502` the agent failed, `503` it cannot run here. The agent re-checks the open Mobaide chats right before it sends `session/delete`.
* An agent answer `-32002` (not found) counts as deleted: `204`.
* Claude Code and Codex have no presence signal, so a session open in their terminal app cannot be blocked. Delete of an active session is implementation-defined in ACP. The confirm text asks the user to close it there first.
* On the relay it runs aside from the tunnel reader, like the list: its first call can start the agent process.

### Delta 2026-12-08: chat retry status

Additive delta within proto-v7 (2026-12-08): **one chat state key. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| State key `retry` | `{attempt, retry_at?, reason, message?}` or `null` (default). Set while the running turn waits to retry a failed model call. `attempt` is an integer ≥ 1. `retry_at` is ISO 8601 UTC, left out when the agent sent no valid time. `reason` is an open string: `rate_limit`, `overloaded`, or `error`; clients read any other value as `error`. `message` is the agent's error text on one line, at most 160 characters, left out when empty. |

* Source: OpenCode's `session_info_update` with `_meta["opencode/retry"]` (`{attempt, nextRetryAt, error: {type, message, status?}}`) on the root session, or `null` when the next attempt starts. `reason` is `rate_limit` for HTTP status 429 or an error type that contains "rate", `overloaded` for 503, 529 or an error type that contains "overload", else `error`. An unknown shape changes nothing. The provider's raw response body and `retryAfterMs` are never forwarded. Subagent (child session) retries are not shown. Other agents send no such signal today; the key is agent-neutral so they can fill it later.
* The agent sets `retry` only while `status` is `running`. It clears it when the `session/prompt` answer arrives (also when the answer still carries a retry), and whenever `status` leaves `running` (Stop, end of a self or external turn, `new_conversation`, `restart`, an agent exit). With no clear from the agent, it clears 60 s after `retry_at` (OpenCode keeps the wait after an interrupt).
* A self turn (OpenCode woken by a subagent) does not end on the 20 s quiet timer while a retry waits: it ends no earlier than 20 s after `retry_at`. A retry wait that comes first, before any content of a turn OpenCode starts by itself, starts that self turn.
* Clients show it in the chat header in place of "Working" (also in place of "Background task"): "Retry 2 at <local time> · Rate limit", "Retry 2 at <local time> · Model overloaded", or "Retry 2 at <local time> · Model error" for any other `reason`. The time comes first, because a narrow header cuts the end of the line. Clients do not show `message` in the header: a long one would push out the retry time. Without `retry_at` the " at <local time>" part is left out. No push alert; the session row's `activity` stays `working`. Older clients ignore the key and show "Working".

### Delta 2026-12-22: Codex and OpenCode chats continue after a usage limit

Additive delta within proto-v7 (2026-12-22): **two more triggers for `limit_wait`. No new field, no version bump; clients and `central_server` are untouched.**

* The wait of [Delta 2026-11-21](#delta-2026-11-21-claude-chat-continues-after-a-usage-limit) also starts when the agent answers the prompt with one of these errors. The shape of the error decides, not the agent type:
  * the ACP quota error: code `-32003` with `data.resetsAt`, an ISO 8601 time with a timezone (`codex-acp` 2.14.0 or later, and any other adapter that follows the ACP "Quotas and limits" RFD);
  * the OpenCode quota error: `data.errorName` is `provider.quota` and `data.retryAfterMs` is a positive number (OpenCode 2.5.1 or later, with any error code). The reset time is the arrival time of the error plus `retryAfterMs`.
* `limit_type` is `null` for both. An error that also has the Claude data (`errorKind`, `rateLimit`) keeps the Claude `limit_type`.
* Without a valid time there is no wait: the chat shows the error and raises `turn_failed`. OpenCode often gives no retry time (for example for an OpenAI subscription). `codex-acp` before 2.14.0 never sends a reset time.
* The rest is the same for all agents: the continue text, the 60 s margin, the 6 h maximum, 3 continues in a row, and the ways to cancel. Codex and OpenCode keep the refused message in the conversation, so it is not sent again.

### Delta 2026-11-21: Claude chat continues after a usage limit

Additive delta within proto-v7 (2026-11-21): **one chat state key. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| State key `limit_wait` | `{queue_id, resets_at, continues_at, limit_type}` or `null`. Set while an automatic continue waits in the queue for a usage limit to reset. `resets_at` and `continues_at` are ISO 8601 UTC; `limit_type` is the adapter's `rateLimitType` (`five_hour`, …) or `null`. |

* Trigger: the agent answers the user's prompt with an RPC error whose `data` has `errorKind: "rate_limit"` and a number `rateLimit.resetsAt` (epoch seconds; `claude-agent-acp` 0.107.0 or later). Since 2026-12-22 the errors of Codex and OpenCode start the wait too, see [Delta 2026-12-22](#delta-2026-12-22-codex-and-opencode-chats-continue-after-a-usage-limit). Without a reset time (an older adapter, another agent) nothing changes.
* The chat puts a continue ("Continue from where you stopped. The usage limit has reset.") first in `queue` and holds the whole queue until `continues_at` (`resets_at` + 60 s). The time is checked on the wall clock every 30 s, so a PC that slept through the reset sends it on wake. Claude Code is expected to keep the refused message in the conversation, so it is not sent again (to be checked against the real adapter with the bump to 0.108.0, #897).
* No wait when the reset is more than 6 h away (a weekly limit) or after 3 automatic continues in a row without a prompt from the user. The error text from Claude Code says when the limit resets.
* `dequeue` of `queue_id` cancels the wait; the messages queued behind it then go out. A `prompt` during the wait cancels it and goes out at once. `new_conversation`, `/clear`, `restart`, the restart after a sign-in and an agent exit drop the wait. `steer` of the held continue fails ("This message waits for the usage limit to reset").
* Attention: a turn that arms a wait raises no `turn_failed`. The continued turn raises `turn_finished` or `turn_failed` as usual.
* Clients show the queued continue as an **Auto-continue** row, "Usage limit reached. Continues automatically at <local time>.", with a Cancel button that sends `dequeue`. Older clients ignore the key and show the continue as an ordinary queued message they can remove.

### Delta 2026-11-21: Copilot sandbox switch

Additive delta within proto-v7 (2026-11-21): **one optional field. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `copilot_options.sandbox` | New bool on `POST /api/sessions` and relay `create_session`, default `false`. Not kept by Auto Scan. |
| `capabilities.cli.copilot.sandbox` | `true` on `GET /api/version` (both transports). Clients show the switch, and send `sandbox: true`, only when the key is `true`. |

* `true` adds `--sandbox` to the Copilot process: `copilot [--allow-all] --sandbox` in a terminal session, `copilot --acp --sandbox` in a chat (also on Restart, and on Continue when the client sends it). The session list command (`copilot --acp` for `session/list`) never gets it, and neither does a `MOBAIDE_ACP_COPILOT_COMMAND` override or the test-mode fake agent.
* `false` adds no flag, not `--no-sandbox`: a sandbox the user saved in Copilot (`sandbox.enabled`) stays on.
* Shell commands then run in Copilot's OS sandbox (macOS Seatbelt; Linux needs `bwrap` 0.5.0+, `slirp4netns` and the other tools `copilot help sandbox` names; Windows needs BaseContainer). The policy is the user's own Copilot sandbox policy. Copilot grants the `session/new` folder, not the chat process's home-folder cwd (measured on 1.0.114: a sandboxed chat could not write to `~`). On a host that cannot run the sandbox, every sandboxed shell command fails.
* `sandbox` and `allow_all` combine: even with allow-all on, a command that asks to leave the sandbox prompts (a permission card in the chat). Copilot honours the flag over ACP since 1.0.103.
* Old agents ignore the field and send no `capabilities.cli.copilot.sandbox` key: clients then hide the switch and send `sandbox: false`, so the wizard never shows a sandbox that does not run. The saved choice stays on the device.

### Delta 2026-11-20: Code Mode in Auto Scan

Additive delta within proto-v7 (2026-11-20): **Auto Scan keeps `code_mode`, and Pi gets an options object. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `claude_options.code_mode` | Now kept by Auto Scan (workspace `auto_scan.claude_options`, templates). Used only with `ui: "terminal"`; a chat ignores it. |
| `opencode_options.code_mode` | Now kept by Auto Scan. Default `true`, as before. |
| `pi_options` | New Auto Scan options object `{code_mode}` (default `false`) on `POST /api/autoscan/start`, workspace `auto_scan.pi_options` and template `settings.pi_options`. |

* `POST /api/autoscan/start` with Code Mode on and a Claude Code (terminal UI) or Pi that is too old answers `400` with the Code Mode version message, before any issue is claimed. A version that cannot be read does not block the start.
* Old agents ignore `pi_options` and keep `code_mode` out of the saved choices. Old clients send no `code_mode`: Claude and Pi scans run without Code Mode and OpenCode scans with it, as before.

### Delta 2026-11-20: Code Mode

Additive delta within proto-v7 (2026-11-20): **one boolean in three options blocks. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `claude_options.code_mode` | `bool`, default `false`. Sets `CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`. Needs Claude Code 2.1.323 or later. Terminal UI only. |
| `opencode_options.code_mode` | `bool`, default `true`. `false` appends `{"action":"execute","resource":"*","effect":"deny"}` to `OPENCODE_CONFIG_CONTENT` and, in the terminal UI, runs `opencode --standalone`. OpenCode 1 is unchanged. |
| `pi_options.code_mode` | `bool`, default `false`. Adds `--tools +codemode`, in terminal sessions and in the chat bridge. Needs Pi 1.1.0 or later. |

* `ui: "chat"` with `claude_options.code_mode: true` answers `422` ("Code Mode for Claude Code works only in the terminal UI").
* A Code Mode launch on a CLI that is too old answers `400` ("Code Mode needs <CLI> <min> or later. This PC has X: run `<cli> update` there, or turn Code Mode off."). The relay proxy now maps a launcher `ValueError` to `400` (it was `500`).
* In Code Mode sessions, Mobaide's Claude hooks carry `"onFailure": "continue"`. A `0` in the user's `settings.json` or managed settings still wins.
* Clients show a **Code Mode** toggle per agent and remember it per device (launch prefs key `codeMode`). Old agents ignore the unknown field.

### Delta 2026-11-19: remove a session's worktree when it stops

Additive delta within proto-v7 (2026-11-19): **one session field, one stop query parameter. No version bump; `central_server` is untouched.**

| Where | Change |
|-------|--------|
| `SessionResponse.worktree_branch` (REST list, `sessions.changed`, `session.updated`) | `str \| null`. The local branch of the linked worktree the agent made (or reused) for a `worktree: true` create, or the one an Auto Scan session runs in. `null` when the session runs anywhere else, when the create fell back to the workspace root, or when the worktree HEAD was detached. |
| `DELETE /api/sessions/{id}?remove_worktree=true` (both transports) | After the stop, the agent removes that worktree and its local branch with `force` (uncommitted changes and unmerged commits are lost). It deletes the `worktree_branch` the client showed, even when the worktree has another branch checked out by then, so a branch the user did not confirm is never deleted. The removal runs as a background delete job (see *workspace Git delete jobs*) and publishes `git.changed`. The answer stays `204` and does not wait for the job. |

* The removal is best effort: the stop has already succeeded. When the busy guard refuses (another session works in the same worktree) or 8 jobs already run, the agent logs it and keeps the worktree. The user's confirmation covers the auto-scan item that owns the worktree, so an Auto Scan session's removal skips that check and then makes the scan stop tracking the worktree. It never removes the workspace root. For every workspace Git delete (this one and the Git screen's), a session or auto-scan item in a sub-folder of a worktree now counts as a holder too, because it loses its working directory when the worktree goes.
* Clients offer the removal in the Stop / Force Stop confirmation only when `worktree_branch` is set, as a checkbox that is never pre-checked (iOS: a sheet, because a confirmation dialog cannot host a toggle). While another session in the list has the same `cwd`, the checkbox is disabled and says why, because the busy guard would refuse the removal. Older agents never send the field, so no client offers it to them.

### Delta 2026-11-18: Auto Scan sources and agents

Additive delta within proto-v7 (2026-11-18, extended 2026-11-19 before release): **one capability, six routes, new optional fields. No version bump; `central_server` is untouched** (its proxy forwards any `/api/...` path).

Auto Scan can now scan the open issues of the workspace's **GitHub** repository (through the GitHub CLI, `gh`) as well as Linear, and run **any built-in agent** on each issue, not only Claude Code, with that agent's own options. The wizard chooses every option; the agent remembers the choices per workspace, and can save them as named **templates**.

| Where | Change |
|-------|--------|
| `capabilities.autoscan` | `{"sources": ["linear", "github"], "clis": [8 kinds], "github_setup": true}`. An agent without it scans Linear only, runs Claude Code only and has none of the routes below. |
| `POST /api/autoscan/start` | New optional fields: `source` (`linear` / `github`), `cli` (`claude`, `codex`, `antigravity`, `opencode`, `copilot`, `cursor`, `junie`, `pi`; absent = `claude`), the chosen agent's options (see **Agent options**), `ui` (`terminal` / `chat`; absent = `terminal`), `interval_minutes` (1–1440; absent = the agent's default, 5 minutes), `initial_prompt` (≤ 32,000 chars; `""` or a blank text clears the saved prompt), `linear_filter` (the `AutoScanFilter` shape), `github_filter`, `linear_api_key`. A missing filter or Linear key, or a source or agent that cannot be used (not installed, Codex not signed in, no chat view for it on this PC with `ui: "chat"`), answers `400` with a `detail` to show. |
| Workspace dict (`GET /api/projects`, `projects.changed`) | New `auto_scan`: `{"source", "cli", "ui", "interval_minutes", "linear_filter", "github_filter", "claude_options", "codex_options", "antigravity_options", "opencode_options", "copilot_options", "cursor_options", "junie_options", "pi_options"}`, each `null` until chosen. `<kind>_options` are the options of the last start with that agent. `auto_scan_filter` stays for older clients (legacy defaults while unset). |
| `AutoScanInstanceDto` | New `source` (default `linear`), `cli` (default `claude`) and `ui` (default `terminal`). `scan_interval_seconds` is the scan's own wait between cycles. |
| `GET /api/autoscan/github/status?project_name=` | `{installed, version, signed_in, account, host, repo, repo_url, problem, can_install, install_command}`. `problem` is the first blocking reason in plain words, `null` when a scan can start. `host` is the host to sign in to; it is `null` for a folder that is not a git repository or has no remote, where signing in cannot help. Clients offer **Sign in to GitHub** only when `signed_in` is false and `host` contains `github`. `404` for an unknown workspace. |
| `GET /api/autoscan/github/labels?project_name=` | `{"labels": [{"name", "color"}], "issue_types": [{"name", "color", "description"}]}` of the repository (up to 200 labels; a label whose name has a comma is left out, since `gh` cannot filter on it). `issue_types` are the repository's enabled GitHub issue types (Bug, Task, Feature…; `color` is GitHub's color name such as `RED`); empty when it has none or GitHub did not say. `400` with `detail` when `gh` cannot read the labels. |
| `GET /api/autoscan/templates` | `{"templates": [AutoScanTemplate]}`, sorted by name. Templates are saved on the PC, for every workspace. |
| `POST /api/autoscan/templates` | `{name, settings}` → `200` with every template. `name`: 1–60 characters after runs of white space become one space. A template with the same name (ignoring case) is replaced and keeps its `id`. `409` when a new name would pass 50 templates, or the list would pass 8 MiB as JSON; `422` for invalid settings. |
| `DELETE /api/autoscan/templates/{id}` | → `200` with every template left; `404` for an unknown id. |
| `POST /api/autoscan/github/setup` | `{project_name, action: "install" \| "sign_in", rows?, cols?}` → `201` with a session dict. The session is a `shell` terminal in the workspace folder that runs the installer or `gh auth login`, and ends with the command (`exits_when_done`). `400` when no installer is known (`install`) or `gh` is missing (`sign_in`); `409` at the session cap. |

**`github_filter`** is `{labels: [1–20 names], assignee: string | null, active_label: string | null, issue_types: [0–20 names]}`. Label names are trimmed, deduplicated, at most 100 characters and contain no comma (`gh` splits option values on commas). A blank `assignee` or `active_label` is `null`. `active_label` must not be one of `labels` (ignoring case): adding it would make the issue match again, so such a filter answers `422`, and a scan with an older stored filter does not add it. `issue_types` (default `[]`) are GitHub issue type names, trimmed and deduplicated ignoring case; when not empty, only an issue whose type is one of them (ignoring case) is taken, and an issue with no type is not. The scan asks GitHub for each trigger label and chosen type (`gh issue list --label <l> --type <t>`, which uses GitHub search), so issues of other types do not fill the 50-issue window; above 10 such pairs it asks once per label for up to 300 issues and drops the other types itself. This needs a `gh` that knows `--type` and the `issueType` JSON field; with an older one the cycle fails with an error that says to update `gh`.

**Agent options.** `claude_options` (the session `ClaudeOptionsModel`), `codex_options`, `antigravity_options`, `opencode_options`, `copilot_options`, `cursor_options`, `junie_options`, `pi_options`. Only the chosen agent's object is used. Each has the fields of the session options of that agent that an Auto Scan keeps — never the worktree, branch, prompt or sign-in fields, since each issue gets its own worktree and starts at once with its prompt:

| Agent | Fields (same names, values and checks as in `POST /api/sessions`) |
|-------|------|
| Claude Code | `model`, `effort`, `plan_mode`, `skip_permissions`, `no_memory`, `fast_mode`, `ultracode`, `append_system_prompt`, `debug`, `focus_mode`, `code_mode` |
| Codex | `model`, `reasoning_effort`, `sandbox`, `approval`, `full_auto`, `auto_review` |
| Antigravity | `model`, `skip_permissions`, `sandbox`, `add_dirs` (not both `skip_permissions` and `sandbox`) |
| OpenCode | `auto_approve`, `code_mode` |
| GitHub Copilot | `allow_all` |
| Cursor | `force` |
| Junie | `plan_mode`, `brave` |
| Pi | `code_mode` |

`claude_options.no_memory` (`bool`, default `false`, here and in `POST /api/sessions`) sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` for terminal and chat sessions: Claude Code does not load or write auto memory, and `CLAUDE.md` files still load. With `false` the agent sets nothing.

A start without the chosen agent's object runs it without asking: Codex `full_auto`, Antigravity `skip_permissions`, OpenCode `auto_approve`, Copilot `allow_all`, Cursor `force`, Junie `brave`. The start saves the object on the workspace (`auto_scan.<kind>_options`) with the other choices. An object a newer agent no longer accepts reads as `null`.

**`AutoScanTemplate`** is `{id, name, updated_at, settings}`. `updated_at` is ISO 8601 UTC. `settings` has `source`, `cli`, `ui`, `interval_minutes`, `initial_prompt` and the eight `<kind>_options`, each possibly `null`, plus `linear_filter` and `github_filter` as drafts: the same fields, but any may still be empty (a GitHub filter without labels, a Linear filter with blank states), so a template can hold a half-made filter. A template never holds a Linear API key. The templates live in `autoscan_templates.json` next to the agent's workspaces file. An entry this agent does not accept (one a newer agent wrote, for example) is left out of the answers but kept in the file; a file that is not a JSON list is moved to `autoscan_templates.json.bak` before the next save.

* A GitHub scan takes the open issues that carry any of `labels` (and, when `assignee` is set, are assigned to it; `@me` is the signed-in `gh` account). Label names match without regard to case, as on GitHub. Taking an issue adds `active_label` (the `state_update` step) and removes the trigger labels it has, in the issue's own spelling (the `label_removal` step), so it is not taken again; an issue whose current labels no longer include a trigger label is skipped even when the label search still lists it. When GitHub refuses the removal, the scan skips the issue until it restarts. A **closed** issue is done: its worktree is removed without `--force`, so git keeps a worktree with uncommitted changes and the scan tries again next cycle (anyone who opened an issue can close it).
* A Linear scan takes an issue by moving it to `active_state` (the `state_update` step) and removing `removal_label` (the `label_removal` step). When neither step takes the issue out of the trigger filter (a key without write access, a state the team does not have, a failed call), the scan skips the issue until it restarts, and the `label_removal` step says "this scan will not take the issue again".
* A done issue (closed on GitHub, at `done_state` on Linear) keeps its worktree while a session runs in that worktree or in a folder below it, because the session would lose its working directory. The scan tries again next cycle.
* Issue events keep their shape. GitHub identifiers are `#<number>`; worktree folders and branches use `gh-<number>-<title words>`.
* The repository is the one `gh repo view` resolves in the workspace folder (it honours `gh repo set-default` and ranks `upstream` before `origin`); its host is the one checked for sign-in. Remote hosts are read like `gh` reads them: an ssh alias resolves through `ssh -G`, and `*.github.com` (such as `ssh.github.com`) counts as `github.com`. Sign-in is checked with `gh auth status --active`, so a stale second account does not block. The `gh` binary: `MOBAIDE_GH_BIN`, then PATH, then the Homebrew, Linux and Windows install folders. It is looked up on every call, so an install made from the app is found at once. `gh` calls run on their own 4-thread pool.
* Over the relay, the three GitHub routes, `POST /api/autoscan/start` and `GET /api/projects/{name}/linear/(labels|states)` run outside the tunnel reader (at most 4 at once, else `503`), and answer `504` after 25 s. The template routes are local file reads and writes, answered inline.
* Installers: Homebrew where present (`brew install gh`); on Windows `winget install --id GitHub.cli`, run directly; on Linux without Homebrew `apt-get`, `dnf`, `pacman` or `zypper` (with `sudo` unless the agent runs as root). Sign-in runs `gh auth login --hostname <host> --git-protocol https` for the host of the workspace's GitHub remote, so the user can sign in with a browser code or paste a token.
* Before an issue is taken, the scan checks that the agent is installed and, for Codex, signed in; otherwise the cycle stops and the issue keeps its labels or state. A GitHub scan launches the agent without the workspace's Linear key (no `.mcp.json`, no `LINEAR_API_KEY`), and with the folder of the `gh` it uses added at the end of the session's PATH, so the agent can run `gh issue view` even when `gh` was found outside PATH.
* Agents: each issue gets the same per-issue worktree Claude Code gets. A non-Claude agent runs as a session of its own kind (`codex`, `copilot`, …), not `auto_scan`, so its attention and keys work as in a normal session. Its options map to the same flags as in a normal session; the "run without asking" switches are Codex `full_auto` (`--dangerously-bypass-approvals-and-sandbox`), Antigravity `skip_permissions` (`--dangerously-skip-permissions`), OpenCode `auto_approve` (`--auto`), Copilot `allow_all` (`--allow-all`), Cursor `force` (`--force`), Junie `brave` (`--brave`). Pi has none. Claude Code keeps `claude_options`.
* The first prompt: the client's prompt (or the saved one, or the source's default), then a blank line, `<Source> issue <id>: <title>`, the issue URL and the description. Control characters other than line feed and tab are removed from the issue text. The issue line and URL are never cut. A prompt too long for the launch is cut in its instruction first (with `[…]`), which keeps room for the first 1,000 characters of the description, and then in the description:
  * A GitHub description is cut at 4,000 characters, since its agent can read the rest with `gh issue view`. A Linear description has no such cut, since only Claude Code can read Linear.
  * Any description is then cut to fit the launch: 32,000 characters, or 24,000 on Windows. A cut description ends with `[…]`.
  * The prompt is passed as Claude `-- <p>`, Codex `-- <p>` (every Codex terminal session now puts its first prompt after `--`), OpenCode `--prompt=<p>`, Antigravity `--prompt-interactive=<p>`, Copilot `--interactive=<p>`, Cursor `-- <p>`, Junie `--prompt=<p>`, Pi `-- <p>`.
  * Through a Windows `.cmd`/`.bat` shim, line breaks become spaces, the cmd.exe characters `" % ! ^ & | < >` are replaced, and the description is cut so the prompt fits 6,000 characters.
* `ui: "chat"` opens each issue's session in the chat view (`ui: "chat"` on the session, as for `POST /api/sessions`), in the same worktree. Only the agents in `capabilities.chat` can; clients offer the choice for those only. The chat sends the first prompt as its first message, so the command-line limits below do not apply; the prompt is still at most 32,000 characters (a GitHub description is still cut at 4,000). A Claude Code chat session has kind `claude`, not `auto_scan`. Every chat session now sends a first prompt it was given, for every agent (before, only Claude Code, Codex and OpenCode did).
* Folder trust: each issue's worktree holds the workspace's own files, so the scan trusts it and no agent asks. A chat session starts without the trust question. Before a terminal or chat session starts, the scan writes the agent's own trust record for the worktree when it has none: Claude Code (`~/.claude.json`), Codex (`config.toml`, for the worktree itself, not the main checkout; nothing is written when the folder or its main checkout already has a record, such as an explicit `untrusted`), Antigravity (`settings.json`), Copilot (`config.json`), Cursor (its `.workspace-trusted` file) and Pi (`trust.json`). Junie signs its records with a keychain key, so Mobaide cannot write one; Junie trusts a worktree whose main checkout it trusts. If the scan cannot record the trust (the agent's file changed under it three times), the scan log says that the session may ask. A folder that is not a git repository gets no record, and a chat there still asks. Chat sessions get the `gh` folder at the end of their PATH too.
* `interval_minutes` sets the wait after each cycle for this scan only; `run-now` still starts a cycle at once.
* Remembered choices: a start saves `source`, `cli`, `ui`, `interval_minutes`, the chosen agent's options, the sent filter and `linear_api_key` on the workspace before the scan starts, also when the start then fails; a start that `409`s or `429`s saves nothing. The prompt is saved once the scan runs. A workspace created without a filter has `auto_scan.linear_filter: null`. An earlier agent wrote the legacy defaults into every workspace; those load as `null` unless the workspace has a Linear key or its last scan was a Linear one.
* An older client (no `source`) starts a Linear scan with the stored filter, or the legacy defaults, and Claude Code, as before.

### Delta 2026-11-18: workspace Git delete jobs

Additive delta within proto-v7 (2026-11-18): **two workspace Git routes, one capability key, one earlier `force_required`. No version bump; `central_server` is untouched.**

`POST …/git/items:delete` removes the worktrees one by one inside one request. A large batch outlasted the relay's 30 s budget: the client lost the results, and with them the force prompt for unmerged branches. The relay reader also awaited the batch inline, so the whole tunnel (even the Git screen's own list) froze until it ended.

| Where | Change |
|-------|--------|
| `POST /api/projects/{name}/git/delete-jobs` | Body `GitDeleteRequest`. The busy guard runs first and answers the same `409 {detail: {busy_by}}` as `items:delete`. Then `202 GitDeleteJobResponse` at once. `409 {detail: {code: "too_many_jobs"}}` while 8 jobs run on the agent. |
| `GET /api/projects/{name}/git/delete-jobs/{job_id}` | `200 GitDeleteJobResponse`. `404 {detail: {code: "job_not_found"}}` for an unknown id (the agent restarted, or the job finished more than 10 minutes ago; at most 100 finished jobs are kept). |
| `GitDeleteJobResponse` | `job_id`, `status` (`running` \| `done`), `total`, `completed` (items processed so far), `results` (`null` while running, then the same per-item results as `items:delete`, in request order). A batch that fails unexpectedly ends `done` with an `error` result for every item, and `git.changed` is published so the list shows the truth. |
| `capabilities.git.delete_jobs` | `true` on agents with the two routes. Clients use the job and poll it every second. They reload the list when the job ends `done` (a relay reconnect can drop the agent's single `git.changed`). They give up at once on `404`, or after 2 minutes with no successful poll (a relay reconnect must not lose the results), and then reload the list too. Without the key they keep `items:delete`. One batch runs at a time per screen. |
| `branch_with_worktree` without `force` | The agent checks whether `git branch -d` would refuse the branch (git's own rule: merged into its upstream when that ref resolves, else into `HEAD`) **before** it removes the worktree. An unmerged branch answers `force_required` and leaves the worktree in place, so the force confirmation removes both. Earlier agents removed the worktree first and kept the branch. |

* The job runs `items:delete`'s batch logic unchanged: the same order, audit events and one `git.changed` when anything changed. It is not cancellable.
* The relay now runs `POST …/items:delete` aside from the tunnel reader (at most 4 at a time, else `503`), so older clients no longer freeze the tunnel. Their request can still time out at the central server; the agent finishes the batch and publishes `git.changed`.
* Golden fixture: new ``tests/protocol_fixtures/dto/agent/GitDeleteJobResponse.json``.

### Delta 2026-11-18: new conversation in a chat session

Additive delta within proto-v7 (2026-11-18): **one chat command, one chat state key, one agent slash command. No version bump; `central_server` is untouched.**

ACP has no "clear" method, and `claude-agent-acp` hides `/clear`. A user who wanted an empty chat had to open New session and go through the wizard again.

| Where | Change |
|-------|--------|
| `'c'` command `new_conversation` | No fields. Starts an empty conversation in the same Mobaide session: a new agent process, then `session/new` with the same folder, extra folders, hooks and system prompt. The config values in use apply again, as for `restart` (required ones stay required). `data: {}`. Refused with "The session is closing" or "The agent is already starting" (also while a `restart` runs). |
| State key `new_conversation` | `true` when the agent takes the command. Clients offer **New conversation** only then. |
| Slash command `clear` | The agent adds `/clear` to `commands` unless the agent itself lists one. Sending `/clear` runs `new_conversation` and answers like a prompt (`queued: false`). |

* What the command does: it cancels a running turn of this session (`session/cancel`, then the process closes), answers open requests as cancelled, drops the queue and the messages kept for a sign-in retry, and never sends the wizard's first prompt again. Then it starts a new epoch with an empty timeline. The state resets `acp_session_id`, `usage`, `plan`, `queue`, `background` and `title` (back to the name from the wizard, or `null`).
* The Mobaide session id, the session row, the folder or worktree, and the folder trust stay. A message sent while the new conversation starts waits in the queue and goes into it.
* The agent keeps the old conversation. The new timeline starts with an info `notice` "Started a new conversation". When the old one was stored (a turn finished, or it was a continued session) and the agent can load sessions, the notice text says how to open it again (Continue a session); otherwise the text is empty.
* On a shared host (live Codex), the agent waits up to 3 s for this session's own turn to stop before the process closes, as closing the session does. A turn that another app started goes on there.
* Clients confirm first, and the dialog says when a running turn stops or queued messages are removed. Older clients ignore the key; on an older agent the command answers "Unknown command".

### Delta 2026-11-16: Junie sessions

Additive delta within proto-v7 (2026-11-16): **one session kind, one options block, three capability entries, one push label. No version bump; `central_server` gained only the "Junie session" push label.** An older agent does not list `junie`, and the clients then disable the card with "Update Mobaide on your PC to use Junie."

Junie CLI (`junie`, JetBrains) is a managed agent of kind `junie`, for terminal and chat sessions.

| Where | Change |
|-------|--------|
| `POST /api/sessions` and relay `create_session` | `cli: "junie"` with `junie_options` (`plan_mode`, `brave`, `worktree`, `branch_name`, `base_branch`). A missing binary answers `503` with `junie_cli_missing`. |
| `capabilities.cli` | A `junie` entry. |
| `capabilities.chat` | A `junie` entry (`resume: true`, `live: false`). |
| `capabilities.voice.cleanup_kinds` | The id `junie`. |
| Session mode order | The id `junie`. Default position: after `cursor`. |

* Binary: `MOBAIDE_JUNIE_BIN`, then PATH, then `~/.local/bin/junie` (on Windows `%USERPROFILE%\.local\bin\junie.bat`), where Junie's install script puts its launcher. `MOBAIDE_ACP_JUNIE_COMMAND` overrides the chat command.
* `plan_mode` starts in Junie's Plan mode: Junie prepares a plan and asks before it changes files. `brave` is Brave mode for this session only: Junie runs every command without asking. Junie's own saved Brave setting is not changed.
* Terminal sessions run the Junie TUI, `junie [--plan] [--brave]`. They raise attention alerts and set `activity` (`working` or `idle`) from Junie CLI command hooks, not OSC 7501: the agent passes a per-session hook file with `--config-location`, and a small script posts each hook to `/internal/hook`. The agent sets `JUNIE_PROGRAM_STATUS=off` for these sessions, so Junie writes no OSC 7501 report and nothing alerts twice.
* A Junie terminal session that starts with no hooks (a Junie without `--config-location` in its `--help`, every Junie session on Windows, no hook endpoint, or a failed hook file write) raises attention and sets `activity` from OSC 7501 reports (`app=junie`, see Delta 2026-11-10) instead. The agent sets `JUNIE_PROGRAM_STATUS=on` unless the user set it, so Junie reports with no support query. Junie 26.11.2 and later write the reports; an older Junie writes none, and such a session raises no alert. `blocked` with a `kind` (permission, question) or with no `kind` (a form Junie asks the user to fill in) gives `awaiting_permission`. Junie also reports `done` when Esc stops a turn, so a `done` within 30 s of a client's Esc or Ctrl+C during a turn raises no alert (Junie on Windows writes it 8-15 s after the stop) (an Esc typed on the PC itself still alerts).
* Chat sessions run the ACP server built into the CLI, `junie --acp=true` (`--brave` added for `brave`), with no adapter. The server takes the session folder from `session/new`.
* Config options: `mode` (Default, Plan, Goal; no category), `model` (grouped by provider), `effort` (`thought_level`) and `brave_mode` (Auto, Brave, Safe; category `mode`). `plan_mode` applies as `mode` = `plan`. A change of `brave_mode` in the chat changes Junie's saved setting, as in its TUI; a Restart does not apply it again (the new process reads the saved value).
* Plan mode: the plan arrives as an agent message, then a permission request "Implement this plan?". After **Confirm and implement**, Junie switches `mode` back to Default and does the work in the same turn; the delivery steps become the timeline `plan`. This request (tool call id `junie-plan-review:…`) is never auto-approved, also not when the chat accepts every other request, and its tool call updates never become tool items.
* `ask_user` and the Goal mode setup arrive as `elicitation/create` form requests. Approvals have the options Yes and No.
* Command output: a finished command becomes a `console` part with the whole output (`rawOutput.output`) and the exit code. Junie's own `content` holds a shortened copy.
* Not live: Continue uses `session/list` and `session/load`. The list holds sessions started in Junie's terminal UI too. Junie matches the `cwd` filter to the exact real path, so the PC agent sends `realpath(cwd)` and gives each row of that folder back the `cwd` as the client sent it.
* Folder trust: over ACP Junie loads the folder's MCP servers, skills, commands and settings without its trust question, so the PC agent asks in the chat. Junie signs its own trust markers (`<JUNIE_HOME or ~/.junie>/trust/*.json`) with a key in the system keychain, so the PC agent only reads them: a folder trusted in Junie's TUI, or inside a folder trusted with "Trust all projects in …", needs no question. A trust given in the chat is kept in `junie-trusted-folders.json` in the agent's state folder, for that folder only (in a linked worktree, for its main checkout too).
* Sign-in: none from the chat. Junie signs in only on the welcome screen of its TUI, so a chat that is not signed in (`-32000` on `session/new`) says to sign in from a Junie terminal session, then Restart.
* No model: Junie offers its free Junie Lite model only in its TUI and in JetBrains apps. A prompt that no model can take answers `-32002` with `data.reason` `model_not_available`; the chat shows an error item that says how to get a model.
* Voice transcript cleanup: `capabilities.voice.cleanup_kinds` lists `junie`, and `POST /api/voice/cleanup` accepts `kind: "junie"`. The run is `junie --output-format json --model junie-lite --allowed-tools=submit --skip-update-check --config-default-locations=false --mcp-default-locations=false --skill-default-locations=false --agent-default-location=false --command-default-location=false --extensions-default-location=junie-extensions` (docs/voice-input.md, *Transcript cleanup*), with the user's `config.json`, MCP servers, skills, custom agents, commands and extensions turned off; the run's environment drops the `JUNIE_*` variables that would add them back or move the run to another folder or session, and `JAVA_TOOL_OPTIONS` gets `-Dstdout.encoding=UTF-8 -Dstderr.encoding=UTF-8`, because Junie's JVM writes piped output in the system code page. It runs on Junie Lite, JetBrains' free model, the only model of a Lite-only account. `--allowed-tools` leaves only `submit`, the tool that ends a run, so the model can run no command. The rules and the transcript are the task, on stdin: with the transcript alone as the task, Junie Lite tried to carry it out. An answer that reports on the cleanup (Markdown headings, list items, bold, or the word "transcript" when the dictated text has none) is a `cleanup_failed`. For Junie Lite, Junie refuses once per run a `submit` that changed no file when it judges the task to need code changes, so dictated orders to create documentation or config files (a README, `.gitignore`, a license file) fail after 7–13 s and keep the text as heard. The user's `~/.junie/AGENTS.md` still applies, and Junie keeps each run in its session history; the chat's session list hides the `voice-cleanup` work folder.
* Not supported for Junie: a model or effort picker in the wizard (`junie list-models` lists every model, also those the account cannot use), sign-in from the chat.
* Test mode runs the fake agent with `--flavor junie`.

### Delta 2026-11-21: OpenCode, Copilot and Antigravity chats follow background work

Agent-side delta within proto-v7 (2026-11-21): **no new key, no version bump; `central_server` is untouched.** One value combination is new: `background: "waiting"` while `status` is `running`.

These three agents can finish work after their `session/prompt` answer, or hold the answer while only background work runs. Before, the chat read "Ready" too early, and the real end raised no alert. They run no Claude Code hooks, so the agent reads each one's own signal:

| Agent | Signal (opted in with `clientCapabilities._meta` in `initialize`) | Effect |
|-------|------|--------|
| OpenCode 2.3+ | `{"opencode/child-session-updates": true}`. `opencode/session/child_update` notifications: `type: "status"` (`created`, `running` → in flight; `completed`, `failed`, `interrupted` → ended) and `type: "update"` (the subagent's own update) | While a subagent is in flight and `status` is `ready`: `background: "working"`, session `activity` `working`, and the finished turn's `turn_finished` waits. When the last one ends, the parent's woken turn alerts at its end, or the alert comes after 20 s when no turn follows. Of the subagent's updates, only `tool_call` and `tool_call_update` show, as tool items with id `<child id>:<tool call id>` and the subagent's title before the tool title. With the opt-in, OpenCode no longer sends them in the parent stream. An older OpenCode ignores the key. |
| GitHub Copilot | `{"github.com/copilot": {"events": ["assistant.turn_start", "assistant.idle", "session.idle"]}}` (a chat that a user starts also sends `approveReadOnlyShellCommands`, Delta 2026-12-22). `github.com/copilot/sessionEvent` notifications; events with `agentId` (a subagent's) are ignored | `assistant.idle` (not `aborted`) during a turn: `background: "waiting"` and `activity` `waiting` while `status` stays `running`, until the next `assistant.turn_start` or the turn's end. With no turn running, `assistant.turn_start` starts a self-started turn, and `session.idle` ends it with `turn_finished`. |
| Antigravity 1.5.10+ | None (agy sends no busy marker) | The fallback below. |

* Fallback for all three: a content update (`agent_message_chunk`, `agent_thought_chunk`, `tool_call`, `tool_call_update`) that comes while `status` is `ready` starts a self-started turn: `status: "running"` with no "Message sent from another app" notice, queued messages wait, and `cancel` sends `session/cancel` and ends it with no alert. It does not start within 1 s of a prompt's answer, during `loading`, or from metadata updates. The turn ends with `turn_finished` after 20 s with no content update, no open request and no tool call of the turn still `pending` or `in_progress`. A turn that Copilot opened with `assistant.turn_start` ends at its `session.idle` instead. Either way, 10 minutes with no content update and no open request end the turn, even with a tool still running.
* An OpenCode child status other than the five above counts as an end.
* Copilot: a second `session/prompt` while the first waits on an attached shell makes Copilot answer the first one `cancelled` (measured on 1.0.112). So queued messages still wait for the prompt's answer. **Send now** (Copilot 1.0.125+) does not have this limit: see Delta 2026-12-22.
* Clients: the chat header shows "Background task" in place of "Working" while `status` is `running` and `background` is `"waiting"`. Older clients keep showing "Working".

### Delta 2026-11-16: chat state `background`

Additive delta within proto-v7 (2026-11-16): **one chat state key. No version bump; `central_server` is untouched.**

After the 2026-11-15 delta, a Claude chat session row reads `working` or `waiting` while a turn's background work runs, but the chat screen read only the timeline `status`, so its header showed "Ready" for that whole time.

| Where | Change |
|-------|--------|
| State key `background` | `"working"` (a workflow or a sub-agent runs), `"waiting"` (only a background shell, a monitor or a scheduled wakeup), or `null`. Not `null` only while `status` is `ready` and the last `Stop` hook listed work in flight (Delta 2026-11-21 adds `"waiting"` while `status` is `running`). It is then the session row's `activity`. |

* Clients show it in the chat header in place of "Ready": "Working in background" for `working`, "Background task" for `waiting`. The composer stays usable, because the main agent waits for input.
* `null` in the quiet window after a turn that left nothing in flight (the session row reads `working` there), and for every chat session without Claude Code hooks (other agents, a CLI that runs no hooks).
* The patch that sets `background` rides in the same `events` frame as the `status` change that causes it, so a client never sees "Ready" in between.
* Older clients ignore the key and keep showing "Ready".

### Delta 2026-11-15: Claude chat follows background work

Agent-side delta within proto-v7 (2026-11-15): **no wire change, no version bump. No client change: every value below already exists.**

Before, a Claude chat session took its `activity` and its `turn_finished` alert from the `session/prompt` answer alone. `claude-agent-acp` answers a prompt while a workflow, a background shell or a monitor still runs, and a turn that Claude Code starts by itself (a task notification, a scheduled wakeup) has no prompt. So the session read `idle` and alerted "Ready" while work was in flight, and the real end raised nothing.

* The agent passes Claude Code hook settings in `session/new` and `session/load` (`_meta.claudeCode.options.settings`): `Stop`, `StopFailure`, `UserPromptSubmit` and `PreToolUse` `http` hooks to `POST /internal/hook`. No `Notification` and no `SessionEnd` hook: the adapter reports a permission request and the agent's exit.
* The adapter gives the settings to the CLI as a process argument, so the hook URLs carry no token. Each hook sends the per-agent token in the `X-Mobaide-Hook-Token` header, which the CLI fills from `MOBAIDE_HOOK_TOKEN` in its environment. `POST /internal/hook` accepts the token from the query or from this header.
* `activity`: `working` while the timeline `status` is `running`. Otherwise the attention gate's value from the last `Stop` payload, as for a Claude terminal session: `working` (a running workflow or sub-agent), `waiting` (only a shell, a monitor or a scheduled wakeup), or `idle` when the quiet window ends.
* `turn_finished`: the gate raises it, 2 s after a `Stop` that lists nothing in flight (a terminal session waits 8 s). The `Stop` of the user's own prompt reaches the gate at the prompt's answer, so no alert comes while that turn runs.
* A turn Claude Code starts by itself shows on the chat screen as a running turn: `status: "running"` from its `UserPromptSubmit` hook to its `Stop` hook, with no "Message sent from another app" notice. Messages sent meanwhile wait in the queue, and `cancel` stops the turn. `steer` on a queued message during such a turn sends it at once as a `session/prompt`, because the adapter steers only a turn it got as a prompt; Claude Code adds it to the running turn, the result is `{steered: true}`, and the turn becomes this session's own. `StopFailure` in such a turn raises `turn_failed`.
* A stopped or failed turn fires no `Stop`. The agent then sets `idle` itself, with no `turn_finished`.
* Fallback: until the first hook of an agent process arrives, the session works as before (the prompt answer raises `turn_finished` at once). This covers a CLI that runs no hooks and a policy that blocks them.
* Other chat kinds are unchanged.

### Delta 2026-11-13: Pi sessions

Additive delta within proto-v7 (2026-11-13): **one session kind, one options block, two capability entries, one push label. No version bump; `central_server` gained only the "Pi session" push label.**

The Pi coding agent (`pi`, pi.dev) is a managed agent of kind `pi`, for terminal and chat sessions.

| Where | Change |
|-------|--------|
| `POST /api/sessions` and relay `create_session` | `cli: "pi"` with `pi_options` (`worktree`, `branch_name`, `base_branch`). A missing binary answers `503` with `pi_cli_missing`. |
| `capabilities.cli` | A `pi` entry. |
| `capabilities.chat` | A `pi` entry (`resume: true`, `live: false`). |
| Session mode order | The id `pi`. Default position: after `copilot`. |

* Binary: `MOBAIDE_PI_BIN`, then PATH, then the folder of Pi's own installer (`~/.pi/agent/bin`), then the npm fallback folders. `MOBAIDE_ACP_PI_COMMAND` overrides the chat command; it must speak ACP.
* `pi_options` has no approval switch: Pi runs its tools without asking, in the terminal and in the chat. The model and the thinking level are picked inside the session.
* Terminal sessions run `pi`. They raise attention from OSC 7501 reports (`app=pi`), with no hooks (see Delta 2026-11-10). Pi sends the support query first; the agent answers it.
* Chat sessions: Pi has no ACP server. The PC agent runs its own bridge (`mobaide/acp/pi_bridge.py`), which speaks ACP to the chat session and Pi's RPC mode (`pi --mode rpc`, JSON lines) to one `pi` process per session, started in the session folder.

| Pi RPC | Chat |
|--------|------|
| `get_available_models`, `set_model` | Config option `model` (`provider/id`; the models of every signed-in provider, grouped by provider). |
| `get_available_thinking_levels`, `set_thinking_level` | Config option `thought_level`, when the model has more than one level. |
| `prompt`, `abort`, `agent_settled` | `session/prompt`, `session/cancel`, the stop reason. |
| `steer` | `_session/steering` ("Send now" for a queued message). |
| Message and tool events | `agent`, `thought` and `tool` items. `bash` output is a `console` part with the exit code; `edit` and `write` carry a diff. |
| `compact`, compaction events | The command `/compact [what to keep]` and a `compaction` item. |
| `get_commands` | The `commands` list (extension commands, prompt templates, skills). Pi's built-in terminal commands (`/model`, `/settings`, …) are not listed: RPC mode does not run them. |
| `extension_ui_request` | `confirm`, and `select` with at most 4 short options: a `permission` request with one button per option. A longer `select`, `input` and `editor`: a `form` request. `notify`: a `notice` item. |
| Session files (`~/.pi/agent/sessions`) | `session/list` and `session/load`: the same sessions that `pi --resume` lists. Pi stores a session with its first message, so a `session/load` of a session with no file (a Restart before the first message) starts it again under the same id (`--session-id`). |

* Not live: a session open in Pi's terminal UI and in the chat is not kept in sync.
* Usage: the context use of the last answer. After each run, a `/compact` and the history of a Continue, the bridge asks for `get_session_stats` and sends its `cost` (USD, the whole session, with tool and compaction usage) in a `usage_update` with the last `used` and `size`. Pi computes the cost from list prices, also for subscription logins, so the bridge sends it only when `pi auth check --provider <provider of the model> --json --no-refresh` reports a login that is not a subscription: `authType` other than `oauth`, or the OAuth of `openrouter` or `radius` (pay-per-token keys). `kimi-coding` counts as a subscription, as in Pi's footer. An unknown answer (an older Pi, a failed check) and a cost of 0 send no cost. The answer is kept per provider while the bridge runs. The cost is Pi's total for the whole session, also after a model change: a session that switches from a subscription to a pay-per-token login shows the subscription turns at list price too, and one that switches to a subscription keeps showing the last cost.
* Bridge command: `pi_bridge.py [--stop-grace <seconds>] <pi command...> [-- <session options...>]`. The options after `--` (Code Mode's `--tools +codemode`) go to each `pi --mode rpc` only; `pi auth check` and `pi --version` run the bare command. `--stop-grace` is the time Pi gets to exit after its input closes, before the first SIGTERM (default 5 s).
* Folder trust: without a terminal Pi skips a folder's own resources instead of asking. So the PC agent asks in the chat when the folder has resources that Pi protects (`.pi/settings.json`, `.pi/mcp.json`, `.pi/extensions`, `.pi/skills`, `.pi/prompts`, `.pi/themes`, `.pi/SYSTEM.md`, `.pi/APPEND_SYSTEM.md`, or `.agents/skills` in the folder or above it), Pi's `defaultProjectTrust` setting is `ask`, and `trust.json` in Pi's folder holds no decision for the folder or a parent. `trust` writes `true` for the real path, as Pi's `/trust` does. A saved "do not trust" is kept: the session starts and Pi skips the resources.
* Sign-in: the account methods `openai-codex` and `anthropic`, and the API-key methods `openrouter-key`, `google-key`, `openai-key` and `anthropic-key` (see Delta 2026-11-11, sign-in from the chat). It is offered when no provider has credentials (`get_available_models` is empty) or Pi refuses a prompt for a missing key, a wrong key or a login it could not renew. Other providers are set up in Pi itself (`/login`).
* Voice transcript cleanup: `capabilities.voice.cleanup_kinds` lists `pi`, and `POST /api/voice/cleanup` accepts `kind: "pi"`. The run is `pi --mode json --no-session --no-tools --no-extensions --no-skills --no-prompt-templates --no-context-files --no-mcp --no-themes --no-approve --offline --thinking off --system-prompt cleanup-prompt.md`, on Pi's default model, with the transcript on stdin (docs/voice-input.md, *Transcript cleanup*). Nothing is stored in Pi's session history.
* The sign-in request `text` can come from the agent's launch plan: Pi's says where to set up the other providers.
* Not supported for Pi: a model or thinking-level picker in the wizard.
* Test mode runs the fake agent with `--flavor pi`.

### Delta 2026-11-12: OpenCode sessions

Additive delta within proto-v7 (2026-11-12): **one session kind, one create-options block, two capability entries, one push label. No version bump (`PROTOCOL_VERSION` is unchanged).** `central_server` gained only the "OpenCode session" push label.

| Where | Change |
|-------|--------|
| Create request | `cli: "opencode"` with `opencode_options` = `{auto_approve: bool = false, initial_prompt: str \| null (up to 32000 chars; no client sends it), worktree: bool = false, branch_name, base_branch, connect: bool = false}`. `ui` is `"chat"` or `"terminal"` as for the other agents. |
| Missing binary | 503 with `opencode_cli_missing`, like `codex_cli_missing`. There is no auth probe: OpenCode starts without an account. |
| `capabilities.cli` | `opencode: {"available": bool}`, with no `models`. A client treats an agent whose list has no `opencode` as too old (it would open a plain shell). |
| `capabilities.chat` | `opencode: {"resume": true, "live": false}`. |
| `capabilities.voice.cleanup_kinds` | Lists `opencode`: `POST /api/voice/cleanup` accepts `kind: "opencode"`. |

* Binary lookup: `MOBAIDE_OPENCODE_BIN`, then PATH, then `~/.opencode/bin/opencode`, npm-global, Homebrew and `~/.bun/bin` (Windows: `%USERPROFILE%\.opencode\bin\opencode.exe`, npm shims, Bun). The Windows installer does not detect OpenCode.
* Terminal sessions run `opencode [--auto]` in the session folder. OpenCode 2 has no `--model` or `--agent` flag, so there is no model option. The launcher sets `OPENCODE_CLI_CONFIG_CONTENT={"tabs":{"mode":"off"}}`, merged into the user's own value (the user's `tabs` key wins), because OpenCode shares one tab set per folder and its status report covers all tabs.
* Terminal attention comes from OSC 7501 (`app=opencode`), which reports only `idle`, `working` and `blocked`. A `working` to `idle` change is the turn end: `turn_finished` after the usual quiet window, unless client input arrived within 2 s before it (an interrupt). `blocked` gives `awaiting_permission` only after it stands 0.5 s (with `--auto`, OpenCode reports `blocked` for about 10 ms per request). There is no `turn_failed`. OpenCode 1.x reports nothing. `activity` follows the reports (Delta 2026-11-23): `working` → `working`, `idle` → `idle`.
* Chat sessions run `opencode acp`, OpenCode's built-in ACP server: no adapter and no Node.js. It runs a server of its own, apart from the TUI's, so a chat and a terminal on one session do not sync. `GET /api/chat/opencode/sessions` lists the stored sessions of a folder, and Continue replays the history. There is no folder-trust gate.
* Chat config options come from OpenCode: `model` (`provider/model`), `mode` (Build or Plan) and `effort` for models with variants. With `auto_approve`, the agent answers each permission request with its "allow once" option and shows no card.
* `opencode_options.connect: true` starts a terminal session that runs `opencode auth login`, OpenCode's interactive provider sign-in. `ui` is forced to `terminal`, no worktree is created and the other options are ignored. The command ends the session as a normal `stopped` session (`SessionConfig.exits_when_done`): never `crashed`. Liveness cleanup removes its row and publishes `sessions.changed`, as for a user stop. Clients show a "Connect a provider" entry on the OpenCode options screen and do not remember the launch options for it.
* The launcher sets `PWD` to the session folder, because OpenCode takes its folder from `PWD` when it is set.
* A provider auth failure in a chat is not a sign-in card. The chat shows "OpenCode could not sign in to the model provider. In New session, pick OpenCode and use Connect a provider, or run `opencode auth login` on the PC. Then tap Restart."
* Voice transcript cleanup runs `opencode run --standalone --agent mobaide-voice-cleanup --title Voice-cleanup --archived --format json` with the transcript on stdin, on OpenCode's default model (one request per cleanup). Since Delta 2026-12-15 it runs on the small model of the default model's provider when there is one. The env drops `PWD` and sets `OPENCODE_DISABLE_PROJECT_CONFIG=1` and `OPENCODE_DISABLE_CLAUDE_CODE=1` (no `~/.claude/CLAUDE.md`). The cleanup agent (`system` = the shared cleanup prompt, deny-all permissions) goes inline in `OPENCODE_CONFIG_CONTENT`, merged into the PC's own value, with a top-level deny-all rule last and `share: "disabled"`. No file is written. An `error` event fails the cleanup even at exit code 0, and any tool event discards the run. OpenCode 1.x has no `--standalone` and OpenCode 2.2.0–2.2.5 have no `--archived`: `cleanup_outdated`. An `OPENCODE_CONFIG_CONTENT` that is not a plain JSON object: `cleanup_failed`. The user's global OpenCode config still applies (its `AGENTS.md`, its MCP servers). Each run (title `Voice-cleanup`) is archived, so it stays out of OpenCode's session picker and `--continue`.
* `GET /api/chat/{kind}/sessions` never lists rows whose folder is the agent's `voice-cleanup` work dir. A page holding only such rows is read on (up to 10 agent pages), so a client never gets an empty page with a cursor.
* The env file keys `MOBAIDE_OPENCODE_BIN` and `MOBAIDE_ACP_OPENCODE_COMMAND` override the binary and the `opencode acp` command.

Golden fixtures: new `tests/protocol_fixtures/dto/agent/OpenCodeOptionsModel.json`; `CreateSessionRequest.json` gains an `opencode_launch` case. Both carry `connect`; `VersionInfoResponse.json` and `VoiceCleanupRequest.json` list `opencode`.

### Delta 2026-12-15: OpenCode voice cleanup on the small model

Agent-only change: **the wire does not change, no version bump, no new capability.** `capabilities.opencode` still has no `models` and no `models_pending` key.

* The OpenCode cleanup adds `--model <provider>/<id>`: OpenCode's small model (its title-model rule, `Model.small`) for the provider of its default model. The agent learns both from `opencode api --standalone GET /api/model/default` and `GET /api/model` in a background probe (when the agent starts with cleanup on, when cleanup is turned on, and after a cleanup once the last probe is more than 10 minutes old). The transcript still goes to the default model's provider.
* No pick (the probe has not finished or failed, the default model is free, the provider has no small model, or the default already is it), or a pick no successful probe has confirmed in the last 10 minutes: the run is the same as before, on the default model. A stale pick also starts a new probe.
* A run whose `--model` OpenCode can no longer route (`error` event `Model unavailable: …`) is retried once on the default model, within the same 20 s budget.

### Delta 2026-11-12: GitHub Copilot sessions

Additive delta within proto-v7 (2026-11-12): **one session kind, one options block, two capability entries. No version bump; `central_server` is untouched.**

GitHub Copilot CLI is a managed agent of kind `copilot`, for terminal and chat sessions.

| Where | Change |
|-------|--------|
| `POST /api/sessions` and relay `create_session` | `cli: "copilot"` with `copilot_options` (`allow_all`, `worktree`, `branch_name`, `base_branch`). A missing binary answers `503` with `copilot_cli_missing`. |
| `capabilities.cli` | A `copilot` entry. |
| `capabilities.chat` | A `copilot` entry (`resume: true`, `live: false`). |
| Session mode order | The id `copilot`. Default position: after `opencode`. |

* Binary: `MOBAIDE_COPILOT_BIN`, then PATH, then the npm fallback folders, then (on Windows) the WinGet link. `MOBAIDE_ACP_COPILOT_COMMAND` overrides the chat command.
* Terminal sessions run `copilot [--allow-all]`. They raise attention from OSC 7501 reports (`app=copilot`; Copilot CLI 1.0.106 or later), with no hooks (see Delta 2026-11-10).
* Chat sessions run the ACP server built into the CLI, `copilot --acp`. The process starts in the home folder and takes the session folder from `session/new`. `allow_all` sets the ACP config option `allow_all` to `on`; the chat shows it and the user can turn it off.
* Mode values are Copilot's Agent, Plan and Autopilot. The model and reasoning-effort options appear only when the account's plan offers more than the Auto model.
* Not live: no attach to a session open in Copilot's terminal UI. Continue uses `session/list` (kept to the requested folder) and `session/load`.
* Folder trust: `copilot --acp` loads a folder's hooks and MCP servers without asking, so the PC agent asks in the chat. The record is `trustedFolders` in `$COPILOT_HOME/config.json` (default `~/.copilot/config.json`). A listed folder also covers the folders inside it. The home folder, a folder above it and a filesystem root are trusted for the session only.
* Sign-in: the method `github` (see Delta 2026-11-11, sign-in from the chat). GitHub Enterprise `--host` sign-in is not offered.
* Command output: a finished command becomes a `console` part with the exit code. Live command output is sent at most once per 0.3 s. The "Info: <path>" note Copilot sends after it creates a file is not shown.
* A continued session whose replay has no title takes it from the agent's session list, for every agent with the list capability.
* Voice transcript cleanup: `capabilities.voice.cleanup_kinds` lists `copilot`, and `POST /api/voice/cleanup` accepts `kind: "copilot"`. The run is `copilot --output-format json --stream off --available-tools=mobaide-no-tools --deny-tool=shell --deny-tool=write --deny-tool=read --deny-tool=url --deny-tool=memory --no-custom-instructions --disable-builtin-mcps --sync-session=off`, on Copilot's default model, with the rules and the transcript on stdin (docs/voice-input.md, *Transcript cleanup*).
* The chat's session list never shows sessions of the `voice-cleanup` work folder (the cleanup runs of Antigravity, OpenCode and Copilot), for every agent.
* Not supported for Copilot: a model or effort picker in the wizard.
* Test mode runs the fake agent with `--flavor copilot`.

### Delta 2026-11-13: Cursor sessions

Additive delta within proto-v7 (2026-11-13): **one session kind, one options block, three capability entries. No version bump; `central_server` is untouched.** An older agent does not list `cursor`, and the clients then disable the card with "Update Mobaide on your PC to use Cursor."

Cursor CLI is a managed agent of kind `cursor`, for terminal and chat sessions.

| Where | Change |
|-------|--------|
| `POST /api/sessions` and relay `create_session` | `cli: "cursor"` with `cursor_options` (`force`, `worktree`, `branch_name`, `base_branch`). A missing binary answers `503` with `cursor_cli_missing`. |
| `capabilities.cli` | A `cursor` entry. |
| `capabilities.chat` | A `cursor` entry. |
| `capabilities.voice.cleanup_kinds` | The id `cursor`. |
| Session mode order | The id `cursor`. Default position: after `copilot`. |

* Binary: `cursor-agent`. `MOBAIDE_CURSOR_BIN`, then PATH, then `~/.local/bin`, then (on Windows) `%LOCALAPPDATA%\cursor-agent\cursor-agent.{exe,cmd}`. `MOBAIDE_ACP_CURSOR_COMMAND` overrides the chat command.
* Terminal sessions run the Cursor TUI, `cursor-agent [--force]`. They raise no attention alert and set no `activity`: the Cursor TUI reports no state (no OSC 7501).
* Chat sessions run the ACP server built into the CLI, `cursor-agent acp` (`cursor-agent --force acp` when `force` is set), with no adapter. The process starts in the session folder, because Cursor reads the folder's rules, hooks and MCP servers from its working directory. The client declares `parameterizedModelPicker` in `clientCapabilities._meta`.
* Mode values are Cursor's Agent, Plan and Ask. The model and the picked model's settings (effort, context, fast) are config options.
* Cursor's own requests: `cursor/ask_question` becomes a form request. `cursor/create_plan` becomes the plan text as an agent message plus a permission request, **Accept plan** or **Reject plan**, which is never auto-approved. `cursor/update_todos` becomes the timeline `plan`. A shell command outside Cursor's allowlist is a normal permission request (allow once, allow always, reject); file edits send none.
* Not live: Continue uses `session/list` and `session/load`, and lists only Cursor chat sessions. A session started in Cursor's terminal UI is not listed.
* Folder trust: `cursor-agent acp` reads the folder's rules, hooks and MCP servers, so the PC agent asks in the chat. The record is `<CURSOR_DATA_DIR or ~/.cursor>/projects/<folder slug>/.workspace-trusted`. A parent folder's record also covers the folders inside it, except the home folder, a folder above it, and a folder fewer than three levels deep.
* Sign-in: the method `cursor` (see Delta 2026-11-11, sign-in from the chat).
* Command output: a finished command becomes a `console` part with the exit code.
* Voice transcript cleanup: `capabilities.voice.cleanup_kinds` lists `cursor`, and `POST /api/voice/cleanup` accepts `kind: "cursor"`. The run is `cursor-agent --print --output-format stream-json --mode ask --trust --model auto`, on Cursor's Auto model (included in the Free plan), not on the model saved in the user's Cursor settings. The run sets `CURSOR_CONFIG_DIR=<state prefix>/voice-cleanup-cursor`, because Cursor saves a run's model as the user's default; the agent copies the user's `cli-config.json` there before each run and never writes the user's own settings. The run's cwd is the `voice-cleanup` work folder, with a `.cursor/cli.json` that denies every tool (docs/voice-input.md, *Transcript cleanup*).
* Not supported for Cursor: a model picker in the wizard, "your turn" alerts for terminal sessions, continuing a session started in Cursor's terminal UI.
* Test mode runs the fake agent with `--flavor cursor`.

### Delta 2026-12-05: Antigravity Gemini API key

Additive delta within proto-v7 (2026-12-05, Gemini API key for Antigravity — agent, web, Android and iOS): **three REST routes, one capability key, one response key and one sign-in method. No version bump; `central_server` is untouched.**

An optional Gemini API key replaces the Google login of `agy` where the user turns it on. One key per agent; four switches, all off by default: `chat` (chats, the Continue list and forks), `terminal` (terminal sessions the user starts), `auto_scan` (Auto Scan sessions in both UIs) and `voice_cleanup`.

* `capabilities.agent_settings.antigravity_key: true` on `GET /api/version`. Clients show the Antigravity section of the agent settings only when it is `true` and the agent lists the `antigravity` CLI.
* `AgentSettingsResponse` gains `antigravity`: `{"key_saved": bool, "use_for": ["chat" | "terminal" | "auto_scan" | "voice_cleanup", …]}`, or `null` on an agent without the key store. `use_for` is empty while no key is saved. The key itself is never sent to a client. `agent_settings.changed` carries it too, also after a chat's sign-in card saved a key or a Google sign-in turned `chat` off.
* `PUT /api/agent/settings/antigravity_key` `{"api_key": string}` (1–512 characters) → `AntigravityKeySaveResponse` (`AgentSettingsResponse` plus `note`: `null`, or text when Google could not be reached and the key was saved unchecked). The agent asks Google first (`GET https://generativelanguage.googleapis.com/v1beta/models` with `x-goog-api-key`; `GOOGLE_GEMINI_BASE_URL` overrides the host). `400 invalid_key` with Google's reason when Google refuses the key or the value is not one token of printable ASCII. The switches stay as they are.
* `DELETE /api/agent/settings/antigravity_key` → `AgentSettingsResponse`. Every switch turns off.
* `PUT /api/agent/settings/antigravity_use_for` `{"use_for": [...]}` → `AgentSettingsResponse`. The listed switches turn on, the others off. `409 no_key` for a non-empty list while no key is saved; `422` for an unknown value.
* `404 not_supported` on an agent without the key store; `500 storage_error` when a file cannot be written. Both transports answer identically; validation errors never echo `api_key`.
* Storage: the key in `<state dir>/antigravity-gemini-key` (`0600`); the switches as `antigravity_use_for` in `<state dir>/agent_settings.json`.
* Chats: after `initialize`, when the session's switch is on (`chat`, or `auto_scan` for an Auto Scan chat) and `authMethods` lists `gemini-api-key`, the agent sends `authenticate {"methodId": "gemini-api-key", "_meta": {"apiKey": …}}` before `session/new`, `session/load`, `session/list` and `session/fork`. An `agy` that answers `-32602` is started again with `GEMINI_API_KEY` in its env and `authenticate` without `_meta`; the chat then adds a `warning` notice that its commands can read the key. An Auto Scan chat does not fall back: its start fails with that reason. The `gemini-api-key` sign-in method is offered only when `authMethods` lists it. The sign-in card `text` says which login the chats use while a key is saved.
* Terminal sessions (and terminal-UI Auto Scan): `GEMINI_API_KEY` in the env and `--settings <state dir>/antigravity-key-settings.json` (`{"modelProvider": "gemini"}`) before the other flags. A `model` the key's catalog does not list is dropped. `capabilities.cli.antigravity.models` lists the catalog of the `terminal` switch's route.
* Voice cleanup: `--settings antigravity-key-settings.json` in its work folder (`toolPermission: strict` plus `modelProvider: gemini`) and the key in its env, with the cleanup model picked from the key's catalog.
* Golden fixtures: `AgentSettingsResponse.json` (every case gains `antigravity`), new `AntigravityUseForRequest.json` and `AntigravityKeySaveResponse.json`, and `antigravity_key` in the `agent_settings_capability` case of `VersionInfoResponse.json`.

### Delta 2026-11-11: sign-in from the chat

Additive delta within proto-v7 (2026-11-11): **one chat request kind, one chat command. No version bump; `central_server` is untouched.**

A chat session can now sign its coding agent in on the PC. ACP agents report a missing or expired login as `authRequired` (`-32000`), and their own sign-in methods open a browser on the PC or expect a terminal. So the PC agent runs the agent's own login command in a hidden PTY and shows what the user needs in the chat.

| Agent | Methods (`id`) | Login command |
|-------|----------------|---------------|
| Claude Code | `claude_ai`, `console` | `claude auth login --claudeai` / `--console`: prints the sign-in page, then reads the code that the page shows. With the browser on the PC it finishes alone. |
| Codex | `chatgpt`, `api_key` | `codex login --device-auth`: prints the page and a one-time code to enter there. `api_key`: the value goes to `codex login --with-api-key` on stdin. |
| Antigravity | `google`, `gemini-api-key` | `agy acp --login`: prints the Google sign-in page, then reads the code (or the address of the page the user lands on). `gemini-api-key` (Delta 2026-12-05): asks for a Gemini API key (`input.secret: true`); the agent checks it with Google, saves it and turns on the session's switch (`chat`, or `auto_scan` for an Auto Scan chat), then the restarted `agy acp` signs in with ACP `authenticate`. With a key already saved, picking the method turns on the switch and signs in with no input; it still asks when this session already sent the saved key, and always in an Auto Scan chat. |
| GitHub Copilot | `github` | `copilot login --device-code`: prints GitHub's device page and a one-time code to enter there. |
| Cursor | `cursor` | `cursor-agent login`: prints a sign-in page that works on any device. No code to type; it finishes alone. |
| Pi | `openai-codex`, `anthropic`, `openrouter-key`, `google-key`, `openai-key`, `anthropic-key` | `pi auth login <provider> --no-browser`: ChatGPT prints a device page and a one-time code to enter there; Claude prints the sign-in page, then reads the code that the page shows. A `*-key` method asks for an API key (`input.secret: true`) and runs `pi auth login <provider> --api-key` (providers `openrouter`, `google`, `openai`, `anthropic`) in a PTY; the key is typed at Pi's prompt, never put in argv. Pi does not check the key; a wrong key fails the first prompt, which offers the sign-in again. `anthropic-key` replaces a Claude account login. |

* When it is offered: `session/new`, `session/load` or a prompt fails with `authRequired`, or claude-agent-acp pushes `_auth/status_update` with `authStatus.kind: "none"`. A user message `/login` (no images) also opens it, unless a turn runs. The state `commands` list gains a `login` entry.
* The request in `requests`: `{"id": "sign-in", "kind": "sign_in", "tool_call_id": null, "title", "text", "stage", "methods": [{id, name, description}], "url", "user_code", "input", "busy", "error"}`.
  * `stage: "choose"`: the client offers one button per method (or one **Sign in** button for a single method). `error` says why the last try failed.
  * `stage: "waiting"`: `url` (always `https://`) is the sign-in page, `user_code` the code to enter there, and `input` (`{label, secret}`) asks for a value; `secret: true` means a password field. `busy` means the agent is waiting for the login to finish.
* Command `sign_in` with `action`: `start` + `method`, `submit` + `value` (≤ 4 096 characters), or `cancel`. The result answers the command; the request itself carries the progress.
* The login's exit code decides: `0` removes the request, starts the agent again (a new session when the agent stored nothing yet, else a reload) and sends the messages the agent refused. Any other code returns to `choose` with the last lines of its output in `error`. A login still running after 20 minutes is stopped.
* A Codex chat create no longer answers `409 codex_auth_required`: the chat opens and offers the sign-in. Terminal Codex sessions keep the `409`.
* Older clients show the request as an unknown kind ("Waiting for an answer").

### Delta 2026-11-11: session activity

Additive delta within proto-v7 (2026-11-11): **one nullable field on the session wire dict. No version bump; `central_server` is untouched.**

The session wire dict (`sessions.changed`, `session.updated`, the `/ws/sessions` snapshot, `GET /sessions`) gains `activity`: `working` while the agent is mid-turn, `waiting` while the main agent is parked and only passive background work runs (Claude Code and Auto Scan terminal sessions only), `idle` between turns, `null` when unknown. `activity` is a free string, so older clients render an unknown value as no chip. A change publishes `session.updated` and never `session.attention`, so it never raises a notification.

| Session | Source |
|---------|--------|
| Claude Code and Auto Scan terminal | The attention gate's hooks. `UserPromptSubmit` → `working`. A `Stop` that lists a running background agent → `working`. A `Stop` that lists only passive work (a background shell, a monitor, a scheduled wakeup) or `session_crons` → `waiting`. Otherwise `idle` when the gate's quiet window ends, even when the alert is muted or deduped. A `PreToolUse` heartbeat from the main agent → `working` and cancels a pending quiet window. A sub-agent tool call → `working` only while the last `Stop` listed in-flight work. `idle_prompt` re-reports the activity the last `Stop` implied, or `idle`. `SessionEnd` → `idle`. `null` until the first hook. |
| Chat (`ui: "chat"`), every kind | The timeline `status`: `running` → `working`, `ready` → `idle`, otherwise `null`. A turn another app on a shared host runs counts too. A Claude chat adds the hooks of Delta 2026-11-15 (`waiting`, and `working` while `ready`). |
| Junie terminal | The same hooks, posted by Junie's CLI command hooks: `UserPromptSubmit` → `working`, `Stop` or `StopFailure` → `idle` when the gate's quiet window ends, an Esc interrupt → `idle`. `null` until the first hook. A session that started with no hooks takes it from its OSC 7501 reports, as in the row below. |
| Codex, Antigravity, OpenCode, GitHub Copilot, Pi, Terminal and custom terminal (PTY) sessions | Their OSC 7501 reports (Delta 2026-11-23): `working` → `working`; `idle`, `done`, `error` and `clear` → `idle`; `blocked` keeps the value. `null` until the first report, and always `null` when the program writes none (Cursor, a plain shell). |

* Only a `running` session reports a value. Clients show a "Working" chip and an animated status square for `working`, and a muted "Background" chip with the static square for `waiting`. A pending `awaiting_permission` or `awaiting_os_permission` outranks it, because the turn waits for the user.
* Gate rule: an `idle_prompt` no longer raises `turn_finished` while the last `Stop` listed in-flight work. It also does not alert again once the quiet window already alerted for the turn. A passive task still in flight when the user types the next prompt stops counting as in-flight work. Task notifications, sub-agent hand-backs and scheduled wakeups are not typed prompts.
* A client keystroke no longer cancels a pending quiet window. It mutes the window's alert, and the window still turns the activity `idle`.
* `stop_hook_active` no longer suppresses a `Stop`. It marks the stop after a continuation that another `Stop` hook forced, and Claude Code advises hooks to let that stop through, so for a well-behaved hook it is the real end of the turn. Before, a session with a blocking `Stop` hook lost that end-of-turn alert when the forced continuation ended within the quiet window. A longer continuation (a `/goal` loop, for example) still alerts once, early.

### Delta 2026-11-10: agent status notifications

Additive delta within proto-v7 (2026-11-10): **one attention reason, two optional payload fields. No version bump (`PROTOCOL_VERSION` is unchanged).**

* New attention reason `turn_failed`. It appears on the session dict `attention`, the agent-bus `session.attention` event and the user-event `reason`. Older clients post nothing for an unknown reason.
* Chat sessions raise `turn_failed` when the agent answers the user's own prompt with an RPC error. They do not raise it when the user pressed Stop, when the process died (that stays `ended`), or when a queued prompt starts next.
* The slim `session.attention` user-event payload gains optional `kind` and `kind_label`. No `kind` (older agent) reads as a Claude session.
* Terminal sessions of kind `codex`, `antigravity`, `opencode`, `copilot`, `pi`, `shell` and `custom_*` have no Claude Code hooks. A `junie` terminal session that started with no hooks joins them (Junie 26.11.2+). They raise attention from OSC 7501 program-status reports (Program Status Protocol rev 0.4, `ESC]7501;state=...[:kind=...][:app=...]`).
* For these sessions the agent answers the support query `ESC]7501;?` and strips it from the replayed stream. For `agy` sessions it sets `AGY_CLI_OSC7501=on` and `AGY_CLI_OSC7501_MESSAGES=brief` unless the user set them.
* Mapping: `blocked` (permission or question) gives `awaiting_permission` at once. `blocked` (auth) is ignored. `done` gives `turn_finished` and `error` gives `turn_failed`, both after a 1.5 s quiet window.
* `working`, `idle`, `clear` and any client keystroke (except DEC 1004 focus reports) cancel a pending alert. `working`, `idle` and `clear` also drop a standing `awaiting_permission`.
* Only a change of state alerts. One session's alerts are at least 5 s apart.
* `claude` and `auto_scan` terminal sessions are unchanged: hooks only. The agent never parses OSC 7501 for them, so nothing alerts twice. They do not raise `turn_failed`.
* Shared-thread dedupe: a Codex chat and a Codex terminal session in the same real folder, on Codex's shared app-server, alert once for the same event within 6 s. Chats on a private app server and managed Codex terminal sessions are excluded.
* Windows ConPTY passthrough of OSC 7501 is unverified.

### Delta 2026-11-09: Antigravity chat sessions

Additive delta within proto-v7 (2026-11-09): **one capability entry, one row field, one create-field mapping. No version bump; `central_server` is untouched.**

Antigravity sessions open in the chat view too (`ui: "chat"` with `cli: "antigravity"`). There is no adapter: the chat session runs the ACP server built into the Antigravity CLI, `agy acp`, with the `agy` that terminal sessions use (`MOBAIDE_AGY_BIN`, then PATH). So chat and terminal sessions share the CLI version, Google sign-in, settings and stored conversations.

| Where | Change |
|-------|--------|
| `capabilities.chat` | An `antigravity` entry (`resume: true`, `live: false`) when `agy` is found and `agy help acp` succeeds (a yes or no answer is kept until the binary changes; a missing `agy` or a failed probe is checked again after 30 s). |
| `ChatStoredSessionsResponse` rows | `open_elsewhere` (bool, default `false`): another app on the PC has the conversation open, so messages sent from both apps can overwrite each other. Only Antigravity sets it. Clients show a warning on the row; they still let the user open it. |
| Antigravity options in a chat create | `skip_permissions` → `agy acp --dangerously-skip-permissions`, `sandbox` → `agy acp --sandbox`, `add_dirs` → `additionalDirectories` of `session/new` and `session/load` (made absolute against the session folder), `model` (a name from `agy models`, e.g. `Gemini 3.8 Flash (High)`) → the `model` config option plus `thought_level` when the name carries a thinking level. A name the agent no longer offers is skipped. `worktree` / `branch_name` as for terminal sessions. |

* `agy acp` works in its own working directory, not in the `cwd` of `session/new`, so each chat session is a separate `agy acp` process started in the session folder. The session list process runs in the home folder.
* `agy`'s `session/list` ignores its `cwd` filter and is not sorted. The PC agent keeps the rows of the requested folder (compared as real paths) and sorts them newest first.
* Folder trust: `agy acp` skips the "Do you trust the contents of this project?" prompt of the `agy` TUI. The PC agent asks in the chat (as for Claude Code and Codex). The record is `trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json`; like `agy`, only the exact folder (real path) counts, never a parent or the repository root. `trust` appends the real path, and records nothing for the home folder, a folder above it or a root (that trust lasts for the session). A chat in a linked worktree also uses the record of its main checkout.
* Conversation lock: every `agy` process that opens a conversation holds an exclusive `flock` on `~/.gemini/antigravity-cli/presence/<conversation id>.lock`, and a second `agy` warns that "sending messages from both may cause conflicts". `agy acp` takes no such lock, so the chat session takes it after `session/new` or `session/load` and keeps it until the chat closes or the agent exits; an `agy` in a terminal then shows its warning. When another app already holds it, the chat shows a `notice` item (severity `warning`) and tries again before each turn. Not on Windows.
* Reload after the lock frees: the other app may have added turns this process never saw. The next message waits in the queue (status `starting`), the session reopens the conversation in a new `agy acp` process (`session/load`, new epoch, as for Restart), shows a `notice` "Loaded the latest messages", and then sends it.
* Continuing a conversation is not live: a conversation still open in an `agy` terminal does not show that terminal's new messages, and the terminal does not show the chat's. `agy acp` has no `_session/steering`; **Send now** goes out as a second `session/prompt` (Delta 2026-11-27).
* Command output: `agy` reports a finished command as one text, `Command exited with code N.` followed by `Command output:` and the output, or by `No output from the command.`. The PC agent turns it into the same `console` part as other agents' command output (see Delta 2026-11-08, Command output).
* The env file key `MOBAIDE_ACP_ANTIGRAVITY_COMMAND` overrides the command. Test mode runs the fake agent with `--flavor antigravity`.

### Delta 2026-11-09: worktree base branch

Additive delta within proto-v7 (2026-11-09, choose the branch a new session's worktree starts from — web, Android and iOS): **one additive REST route, one additive session-create field, one additive capability key, no version bump.** Both transports are byte-identical.

#### Base-branch list route

``GET /api/projects/{name}/git/worktree-bases`` → ``WorktreeBasesResponse``:

```json
{
  "default": "origin/main",
  "last_used": "origin/develop",
  "refs": [
    {"ref": "origin/main", "kind": "remote", "subject": "…", "committed_at": "2026-11-08T10:15:00+00:00"},
    {"ref": "wip", "kind": "local", "subject": "…", "committed_at": "…"}
  ]
}
```

* ``refs`` lists every local branch (``kind: "local"``, the bare name) and every remote-tracking branch (``kind: "remote"``, ``<remote>/<name>``). ``<remote>/HEAD`` and refs under no configured remote are left out.
* Order: ``default`` first, then the others by tip commit date, newest first.
* ``default`` is the repository's default branch: ``origin/HEAD`` first, then ``origin/<MAIN_BRANCH>``, then the local ``<MAIN_BRANCH>`` (agent setting, default ``main``). ``null`` when none exists; the agent then branches from ``HEAD``.
* ``last_used`` is the ``base_branch`` of the last worktree session created in this workspace, from any client. It is stored in the agent's ``projects.json`` (never in the public workspace row) and follows a rename. ``null`` when unset or when that ref no longer exists.
* ``default`` and ``last_used`` are always ``null`` or a ``ref`` present in ``refs``.
* The route first runs a best-effort ``git fetch --all --prune`` (no sign-in prompt, 10 s limit, 60 s backoff after a timeout, one shared fetch per repo, a fetch younger than 30 s is reused; ``?refresh=true`` skips the reuse and the backoff, see *Delta 2026-12-21: base-branch Refresh*). Offline, it lists the cached refs, so the reply can take up to about 10 s on a slow remote. Errors are the workspace-git ones: ``404`` unknown workspace, ``400`` not a git repository, then the session git vocabulary.

Clients preselect ``last_used``, then ``default``, then nothing (the agent's own default).

#### ``base_branch`` on session create

``base_branch: str | null`` (default ``null``) joins ``branch_name`` in ``claude_options``, ``codex_options``, ``antigravity_options`` and the top-level Terminal-mode fields of ``POST /api/sessions`` and the relay ``create_session`` control message. It applies only when ``worktree`` is ``true`` on a git workspace:

* A local branch name is used first (``refs/heads/<base>``). Otherwise, when ``<base>`` starts with a configured remote name, the agent fetches that remote (best effort) and uses ``refs/remotes/<base>``. Full refnames keep a same-named tag from winning.
* An unknown base or one starting with ``-`` fails the create with the usual worktree ``400`` (``Could not create worktree on branch <b>: base branch '<base>' not found``).
* ``null`` or blank keeps the old start point (fetch ``origin``, then ``default`` above, then ``HEAD``).
* The base is ignored when the worktree or the branch already exists and is reused. It is then not resolved, so a deleted base does not block reopening the branch.
* After a successful worktree resolution the agent records the base as the workspace's ``last_used``. A ``null`` base (the "Default branch" row) clears it.
* Older agents ignore the field and branch from their default.

#### Worktree-base capability key

``GET /api/version`` ``capabilities.git`` gains ``"worktree_base": true`` (both transports). Clients show the base-branch picker only behind it.

Golden fixtures: new ``tests/protocol_fixtures/dto/agent/WorktreeBasesResponse.json``; the ``full`` cases of ``ClaudeOptionsModel``, ``CodexOptionsModel``, ``AntigravityOptionsModel`` and ``CreateSessionRequest`` gain ``base_branch``.

### Delta 2026-12-21: base-branch Refresh

No version change: one additive query parameter and one additive response field on ``GET /api/projects/{name}/git/worktree-bases`` (both transports). ``central_server`` is untouched.

| Where | Change |
|-------|--------|
| Query ``refresh`` | ``bool``, default ``false``. ``true`` runs the remotes fetch even when a fetch younger than 30 s would be reused or the 60 s backoff after a timeout would skip it. A fetch that is already running for the repo is joined, not started twice (git's ref locks would fail the second one). The 10 s limit and the wait stay the same. A value that is not a boolean answers ``422`` on both transports. |
| ``WorktreeBasesResponse.fetch_failed`` | ``bool``, default ``false``. ``true`` when the fetch behind this reply failed, timed out, was skipped by the backoff, or was still running when the reply was built. ``git fetch --all`` fails when any one remote fails, so the ``kind: "remote"`` refs of at least one remote are then those of its last successful fetch. A reused fetch reports its own outcome. |

* Clients show a Refresh button in the open base-branch picker: the sheet header on Android, the sheet toolbar on iOS, next to the filter on web. It sends ``refresh=true``, keeps the shown list until the answer, then replaces it. A pick that the new list no longer has falls back to ``last_used``, then ``default``.
* The picker shows a one-line notice when ``fetch_failed`` is ``true`` ("Couldn't fetch all remotes. Remote branches may be out of date.") or when the Refresh request itself failed ("Couldn't refresh branches. Showing the previous list.").
* Older agents ignore ``refresh``, so Refresh reloads the list with the 30 s reuse, and never send ``fetch_failed``, which clients read as ``false``.

Golden fixtures: ``tests/protocol_fixtures/dto/agent/WorktreeBasesResponse.json`` carries ``fetch_failed`` in every case and gains a ``fetch_failed`` case with ``true``.

### Delta 2026-11-08: Codex chat sessions, live Codex sessions, Send now

Additive delta within proto-v7 (2026-11-08): **one capability key, one chat command, one chat state key. No version bump; `central_server` is untouched.**

Codex sessions open in the chat view too (`ui: "chat"` with `cli: "codex"`), through [`@agentclientprotocol/codex-acp`](https://github.com/agentclientprotocol/codex-acp). It runs the host's own `codex app-server` (`CODEX_PATH`), so chat and terminal sessions share the CLI version, login, settings and stored sessions.

| Where | Change |
|-------|--------|
| `capabilities.chat` | A `codex` entry when the adapter can run. Every entry gains `live`: `true` when sessions stay in sync with the agent's own apps on the PC (Codex on macOS and Linux). Missing `live` reads as `false`. |
| `'c'` command `steer` | `queue_id`. Sends a queued message into the running turn now (`_session/steering` with `idleBehavior: "promptRequired"`). `data: {steered: true}` when the turn took it (the message leaves the queue and shows as a `user` item); `{steered: false}` when no turn could take it (it stays first in the queue and runs next). A `dequeue` of a message being steered fails. |
| State key `steering` | `true` when the agent can take a message during a turn (`initialize._meta.steering.supported`). Clients offer **Send now** on queued messages only then. |

* Codex options map onto the session: `full_auto`, or sandbox `danger-full-access` with `approval: never` → mode `agent-full-access`; sandbox `read-only` → `read-only`; anything else → `workspace-write`, where a person (not Codex's reviewer model) approves each step outside the sandbox (the chat's mode chip offers Auto review). The mode is required: when the agent cannot apply it, the session does not start (error with Restart) instead of running in the agent's default mode. `model` → `model`, `reasoning_effort` → `reasoning_effort`, `initial_prompt` → the first prompt. A Codex sign-in that is missing answered `409 codex_auth_required`, as for terminal sessions, until the 2026-11-11 delta "sign-in from the chat".
* Codex's trust record is `[projects."<folder>"] trust_level` in `$CODEX_HOME/config.toml` (default `~/.codex`). Like Codex, the agent looks up the folder (real path, then as given), then its git repository root, then the main checkout of a linked worktree; the first key found decides, and no other parent folder counts. `trust` appends a `trust_level = "trusted"` table for the main checkout (or the repository root, or the folder), and records nothing for the home folder, a folder above it, a root, or a folder the file already lists (that trust lasts for the session).

#### Live Codex sessions

`codex` in a terminal keeps its sessions in Codex's shared app-server (the daemon behind `codex agents`, control socket `$CODEX_HOME/app-server-control/app-server-control.sock`, JSON-RPC over a WebSocket). When that socket answers at session start, the chat session joins it through `mobaide/acp/codex_bridge.py`, a stdio-to-WebSocket relay that the adapter starts as its app-server. Mobaide never starts the daemon itself, and uses a private app-server instead on Windows, for a workspace with a conda env (the daemon runs commands with its own environment), or when the socket does not answer.

* "Continue a session" then opens a session that is live in a terminal: both sides see the conversation and can send messages.
* Codex reports its thread status in `session_info_update._meta.codex.threadStatus`. A turn that another app started shows as `status: "running"` after a `notice` item ("Message sent from another app on your PC"), also when it was already running as the chat opened; the adapter does not forward that message's text. Prompts sent meanwhile wait in the queue, and `cancel` stops that turn (after 15 s without an end report the chat returns to `ready`).
* Closing the chat cancels only the turn it started and does not send `session/close`, which would stop a turn of the other app.

#### Command output

Tool calls can carry command output in `_meta` instead of content: `terminal_output` (replaces) and `terminal_output_delta` (appends) `{terminal_id, data}`, and `terminal_exit` `{exit_code}` (Codex always; Claude Code for background commands). The agent turns it into one `text` part, a fenced `console` block without escape sequences (a carriage return overwrites its line), plus `Exit code N` when it is not 0. While the command runs, the part holds the last 8 KB and the item is re-sent at most every 0.3 s; when it ends, the usual 32 KB head and tail of the last 128 KB. `terminal` content parts are dropped.

#### Adapter install

The PC agent no longer runs the adapters through `npx`: `npm exec` exports its own settings (`npm_config_ignore_scripts` …) into the adapter, and from there into every command the coding agent runs. The adapters are pinned (`claude-agent-acp@0.110.1`, `codex-acp@2.13.0`), installed once with `npm install --ignore-scripts --omit=optional --before=<release date>` into `<state prefix>/acp-adapters/<name>-<version>/`, and started with `node`. `--before` resolves the adapters' dependency ranges to versions published before the pinned release. Optional dependencies are the adapters' bundled copies of the CLIs, which chat sessions never use. The first chat session after an install or an update shows a "Setting up …" notice while npm runs. An adapter command on PATH, or `MOBAIDE_ACP_CLAUDE_COMMAND` / `MOBAIDE_ACP_CODEX_COMMAND`, still wins. Test mode runs the fake agent with `--flavor codex` for Codex.

### Delta 2026-11-07: chat sessions (ACP)

Additive delta within proto-v7 (2026-11-07): **one session wire field, two create fields, one capability key, one REST route and two frame types on the existing per-session socket. No version bump, and `central_server` is untouched** (the REST proxy and the session socket are opaque to it).

A session can now run in the structured **chat UI**. The agent then starts an [Agent Client Protocol](https://agentclientprotocol.com) agent (for Claude Code: `@agentclientprotocol/claude-agent-acp`, which drives the host's own `claude` binary) as a stdio JSON-RPC subprocess, and turns its updates into an agent-agnostic timeline. The code is `mobaide_agent/mobaide/acp/`.

#### Chat capability, create fields and wire field

| Where | Change |
|-------|--------|
| `GET /api/version` | `capabilities.chat` maps each agent kind that can start in the chat UI on this host to `{"resume": bool}`, e.g. `{"claude": {"resume": true}}`. A missing kind means "not on this host" (for Claude: no `claude-agent-acp` and no `npx`). A missing `chat` key means an older agent. |
| `POST /api/sessions`, `create_session` | `ui`: `"chat"` \| `"terminal"` \| null (null = terminal). `chat_resume_id`: chat only, an id from the route below — continue that stored session instead of starting one. A resume of a session that is already open answers with the open session. |
| Session wire dict | `ui`: `"chat"` or `"terminal"`. Clients open the chat screen for `"chat"` and the terminal for anything else. |

* `ui: "chat"` for a kind without a chat agent → `400`. No runnable adapter on the host → `503` with `chat_unavailable: true`.
* Claude options map onto the ACP session: `skip_permissions` / `plan_mode` → the `mode` config option (plan mode is required: when the agent cannot apply it, the session does not start, as for the Codex mode), `model` / `effort` / `fast_mode` / `ultracode` → the matching config options, `append_system_prompt` → `systemPrompt` (append), `initial_prompt` → the first prompt (new sessions only). The config options also apply to a resumed session, and Restart re-applies the values in use before it. `debug` and `focus_mode` are terminal-only.
* The env file key `MOBAIDE_ACP_CLAUDE_COMMAND` overrides the adapter command. `MOBAIDE_ENV=test` runs the scripted fake agent `mobaide/acp/fake_agent.py` (set `MOBAIDE_ACP_REAL=1` to keep the real one).

#### Stored sessions route

`GET /api/chat/{kind}/sessions?cwd=<abs>&cursor=<opaque>` → `ChatStoredSessionsResponse` `{"sessions": [{"session_id", "cwd", "title", "updated_at", "open_session_id"}], "next_cursor"}`, newest first.

* It lists every session the agent stored on the host, also those started outside Mobaide (for example `claude` in a terminal), except the sessions of the `voice-cleanup` work folder, which are dropped before the page is cut. This is how a client continues them; there is no live attach to a running TUI.
* `open_session_id` names the open Mobaide chat session that already shows the row.
* Errors carry `{"detail"}`: `400` bad `cwd` or cursor, `404` no chat agent of that kind, `409` the agent cannot list, `502` the agent failed, `503` it cannot run here, or its adapter is still installing for first use (the install goes on; retry in a minute).
* On the relay it runs aside from the tunnel reader, like the voice routes: its first call starts the agent process.
* `can_delete` and `DELETE /api/chat/{kind}/sessions/{session_id}` (→ `204`): see *Delta 2026-11-21: delete a stored chat session*.

#### Chat frames on the session socket

Chat sessions use the same `/ws/session/{id}` and `CH_SESSION_IO` channel. Two frame types join the PTY set; each payload is one UTF-8 JSON object:

| Byte | Direction | Payload |
|------|-----------|---------|
| `0x63` `'c'` | client → agent | a command: `{"id", "op", …}` |
| `0x61` `'a'` | agent → client | a frame: `snapshot`, `events` or `result` |

* On attach the agent sends the state frame and, inside the usual `'b'` … `'e'` markers, one `'o'` frame telling a client without chat support to update. Chat clients ignore those three and send `sync`.
* The relay broadcasts agent frames to every attached client, so frames are idempotent and command results carry the command `id`.

| Command `op` | Fields | Effect |
|--------------|--------|--------|
| `sync` | `epoch?`, `after_seq?` | The missed `events` (or an empty `events` ack), else a `snapshot`. No `result`. |
| `prompt` | `text`, `images?` (`[{mime, data}]`, ≤ 4, base64 ≤ 1.5 MB each and ≤ 3.5 MB together, so the frame stays under the 4 MiB tunnel limit), `mentions?` (relative paths, ≤ 10; Delta 2026-11-27 file mentions) | Sends the message, or queues it while a turn runs (`data: {queued, queue_id}`). |
| `cancel` | — | Cancels the turn (`session/cancel`); pending requests are answered as cancelled. |
| `set_config` | `config_id`, `value` | `session/set_config_option` (or `session/set_mode` for agents without config options). |
| `respond` | `request_id`, `option_id` or `action` + `values` | Answers a permission or a form question; the first answer wins. |
| `dequeue` | `queue_id` | Removes a queued message. |
| `restart` | — | After a failure: respawns the agent and reloads the conversation (new epoch). |
| `new_conversation` | — | Starts an empty conversation with the same settings in a new agent process (new epoch) (Delta 2026-11-18). |
| `cancel_subagent` | `subagent_id` | Stops one subagent; the turn goes on (Delta 2026-11-25). |
| `fork` | `item_id?` | Copies the conversation, all of it or up to that answer, into a new chat session (Delta 2026-11-27 "fork a chat"). |
| `sign_in` | `action` (`start` + `method`, `submit` + `value`, `cancel`) | Drives the `sign_in` request (Delta 2026-11-11 "sign-in from the chat"). |

| Frame `t` | Fields | Client action |
|-----------|--------|---------------|
| `snapshot` | `epoch`, `seq`, `truncated`, `state`, `items` | Replace everything. |
| `events` | `epoch`, `seq`, `events[]` with own `seq` | Apply in order: `item` (upsert by `id`), `append` (add `text` to an item), `remove` (drop the item with that `id`; an unknown `id` is a no-op), `state` (shallow-merge `patch`). Skip an unknown event type but count its `seq`. On a gap or another epoch, send `sync`. |
| `result` | `id`, `ok`, `data?`, `error?` | Resolve the command with that `id`; ignore others. |

* State keys: `status`, `error`, `agent`, `title`, `cwd`, `acp_session_id`, `config`, `commands`, `usage`, `plan`, `requests`, `queue`, `prompt_caps`, `turn_started_at`, `cancelling`, `steering` (Delta 2026-11-08), `background` (Delta 2026-11-16), `new_conversation` (Delta 2026-11-18), `limit_wait` (Delta 2026-11-21), `prompt_suggestions` (Delta 2026-11-27), `fork` (Delta 2026-11-27 "fork a chat"), `retry` (Delta 2026-12-08 "chat retry status").
* Item types: `user`, `agent` (`fork_point`: Delta 2026-11-27 "fork a chat"), `thought`, `tool`, `notice`, `compaction`, `turn_end`, `error`, `subagent` (Delta 2026-11-25). Tool content parts: `text`, `diff` (a unified diff the agent computes), `image`, `link`, `resource`, `terminal`.
* Bounds: text parts 32 KB, message texts 256 KB, diffs 48 KB / 1 200 lines, a snapshot ~2 MB (`truncated` marks dropped older items).
* Attention works as for terminal sessions: a pending request raises `awaiting_permission`, a finished turn `turn_finished`, an agent exit `ended` (`exit_reason: process_exited`). A Claude chat raises `turn_finished` from Claude Code hooks (Delta 2026-11-15). An RPC error on the user's own prompt raises `turn_failed` (not after Stop, not on process death, not when a queued prompt starts next, not when a usage-limit wait is armed (Delta 2026-11-21)).

#### ACP use

| ACP surface | Used for |
|-------------|----------|
| `initialize` | Client capabilities `session.notices`, `session.compaction`, `session.configOptions.boolean`, `elicitation.form`; `subagents` for Claude, Codex and Cursor (Delta 2026-11-25). No `fs` or `terminal`: the agent already works on the host. |
| `session/new`, `session/load`, `session/list`, `session/close` | Create, continue (with history replay), list, close. |
| `session/fork` (unstable) | Fork a chat (Delta 2026-11-27 "fork a chat"). |
| `session/prompt`, `session/cancel`, `session/update` | Turns and the timeline. |
| `session/set_config_option`, `session/set_mode` | Mode, model, effort and other options. |
| `session/request_permission`, `elicitation/create` (form) | Approval cards and question forms (Claude's AskUserQuestion). |
| `$/cancel_request` (from the agent) | Cancels the agent's open request with that `requestId`: its card leaves `requests`, `awaiting_permission` clears when no card is left, and the reply is error `-32800`. An answer the user already gave wins. An unknown or finished id is ignored. |

An agent run over ACP skips its own "trust this folder?" prompt. So before `session/new` or `session/load`, the PC agent checks the agent's trust record (for Claude Code, `projects[<folder or a parent>].hasTrustDialogAccepted` in `~/.claude.json`, real paths only, and parents only up to the enclosing git repository root — stricter than the CLI, which walks every parent). For a folder that is not trusted, it publishes a `permission` request (`tool_call_id: null`, options `trust` / `decline`) in the normal `requests` state. `trust` records the trust the way the CLI does and continues; for the home folder, a folder above it or a root it records nothing, and the trust lasts for this session only (Restart does not ask again). `decline` ends the start with an error that offers Restart. The adapter process itself runs in the home folder (how it is installed: Delta 2026-11-08).

A linked git worktree uses the trust of its main checkout (for Codex, by Codex's own rule: Delta 2026-11-08). When the agent's record trusts the main checkout, the PC agent does not ask: it writes the same record for the worktree and starts the session. When it does not, `trust` records both folders (only the worktree when the main checkout is the home folder, a folder above it or a root). The link counts only when the main repository's own `.git/worktrees/<n>/gitdir` names the worktree back, so a folder with a copied `.git` file gets no trust, and never when the main checkout is inside the worktree. Pi's saved "do not trust" on the main checkout is kept: the chat does not ask, and Pi skips the resources.

#### Chat golden fixtures

`tests/protocol_fixtures/frames/chat_frames.json` (every command and frame), and `ChatStoredSessionsResponse.json` plus new cases in `SessionResponse.json`, `CreateSessionRequest.json` and `VersionInfoResponse.json` under `dto/agent/`.

### Delta 2026-11-04: reorderable new-session lists

Additive delta within proto-v7 (2026-11-04, drag-to-reorder in the new-session wizard): **one additive ``central_server`` REST resource, one additive user-event kind, no version bump.** The agent is untouched.

**Workspaces** reuse the agent's existing ``PATCH /api/projects/order`` (full name list; the ``200`` body is the re-sorted list, and ``projects.changed`` follows). The order lives in the agent's ``projects.json``, so every client shows it.

**Mode-picker cards** (the "agents" step) are ordered per account on the central server:

| Route | Body | Result and notes |
|-------|------|------------------|
| ``GET /api/session-mode-order`` | none | ``{"order": [str], "version": int, "updated_at": str \| null}``. ``order: []``, ``version: 0`` and ``updated_at: null`` until the first save. |
| ``PUT /api/session-mode-order`` | ``{"order": [str]}`` | Full replace; same body as ``GET``. ``[]`` restores the default order. |

* Dashboard/user JWT, non-admin.
* Each id matches the shortcuts ``KIND_PATTERN`` (``^[a-z0-9_]{1,32}$``): ``claude``, ``codex``, ``antigravity``, ``opencode``, ``copilot``, ``cursor``, ``junie``, ``pi``, ``auto_scan``, ``shell``, ``custom_<12hex>``. At most 64 ids, no duplicates → else ``422``. The server stores the ids opaquely and does not check them against the live custom types.
* ``version`` grows by one on every change. A ``PUT`` of the stored order changes nothing and pushes nothing.
* A change pushes the user event ``session_mode_order.updated`` with the same body to every user-events socket of the account. Clients keep the higher ``version`` of the cached and incoming snapshot, and reconcile with ``GET`` on every user-events connect.
* Clients apply the list the same way: a card the list names is ranked by its place there; a card it does not name (a custom type created after the last save, a mode a newer client added) keeps its default place among the other unnamed cards, after the named ones; an id that names no card is skipped.
* Stored in ``user_session_mode_orders`` (``PRAGMA user_version`` 23, Alembic ``0021``) and purged with the account.

Older clients ignore the event kind and never call the route, so they keep the default order.

### Delta 2026-11-03: voice transcript cleanup

Additive delta within proto-v7 (2026-11-03, voice transcript cleanup — web, Android and iOS): **one additive REST route, one additive capability key, no version bump.** An opt-in, per-agent client setting, offered in Claude Code sessions at first (Codex and Antigravity below), has the session's AI agent tidy a dictated transcript before the review: fillers, stutters and false starts go, self-corrections keep the final version, and punctuation and technical terms are fixed.

* ``capabilities.voice`` gains ``"cleanup": true`` (the route exists;
  whether Claude Code is installed is only known when it runs). Clients
  offer the setting only when the key is present.
* ``POST /api/voice/cleanup`` ``{"text"}`` (1–6000 characters) →
  ``VoiceCleanupResponse {"text"}``: the cleaned text, or the input when
  there was nothing to clean. It is independent of the speech model's
  install state. The agent runs one hidden ``claude -p --model haiku
  --effort low --safe-mode --no-session-persistence --tools=
  --system-prompt-file cleanup-prompt.md --output-format json`` per call, with
  the transcript on stdin (never argv) in an agent-owned directory that
  holds only the prompt file, under the user's own Claude Code login. No
  session is created, persisted or listed. It answers within 20 s (under
  the relay's 30 s proxy timeout), runs at most two at once, and never
  logs the text. A running cleanup, like an open dictation, makes the
  auto-updater defer its restart. Both transports answer
  byte-identically, and the relay runs the call off the tunnel reader
  like the other voice routes.
* Refusals (``{"detail": {"code", "message"}}``):
  * ``503 cleanup_unavailable``: no Claude CLI, or an agent built without a
    cleaner.
  * ``503 cleanup_outdated``: the CLI predates ``--safe-mode`` (2.1.169).
  * ``409 cleanup_busy``.
  * ``503 cleanup_timeout``.
  * ``503 cleanup_failed``: ``message`` carries the CLI's own error text,
    such as "Not logged in". It also covers an answer longer than twice
    the input plus 200 characters, which means the model replied to the
    text instead of cleaning it.
  * ``422`` validation.
* Clients fall back to the raw transcript on any failure and say why. The
  web review keeps the original one tap away. Clients wait at most 35 s
  for the answer.
* Golden fixtures: ``VoiceCleanupRequest.json`` and
  ``VoiceCleanupResponse.json``. The ``voice_capability`` case in
  ``VersionInfoResponse.json`` carries the new key.
* The setting is stored on the agent, so every client of it shares one
  choice (2026-11-07):
  * ``VoiceStatusResponse`` gains ``cleanup_enabled`` (bool, always
    emitted; clients read a missing key as ``false``). It does not depend
    on the install state and survives ``DELETE /api/voice/model``.
  * ``PUT /api/voice/cleanup/settings`` ``{"enabled": bool}`` (strict
    bool) → the full ``VoiceStatusResponse``. The agent stores it in
    ``<voice root>/cleanup.json`` and publishes ``voice.changed``, so the
    other clients update live. ``500 storage_error`` when the file cannot
    be written; ``422`` validation. Both transports answer identically.
  * The first-opt-in privacy notice stays per device.
  * Golden fixtures: ``VoiceCleanupSettingsRequest.json``; every
    ``VoiceStatusResponse.json`` case carries ``cleanup_enabled``.
* Codex and Antigravity sessions clean up too, each with its own CLI's
  cheapest model (2026-11-08):
  * ``capabilities.voice`` gains ``"cleanup_kinds": ["claude", "codex",
    "antigravity"]``, the session kinds the agent can clean up for.
    Clients offer cleanup in a session whose ``kind`` is in the list. An
    agent with ``"cleanup": true`` and no ``cleanup_kinds`` (or a
    malformed one) means ``["claude"]``.
  * ``VoiceCleanupRequest`` gains ``kind`` (one of those strings; absent
    means ``"claude"``, anything else is a ``422``). Clients always send
    the session's kind. The agent runs that kind's CLI, resolved like its
    sessions (``MOBAIDE_CODEX_BIN`` / ``MOBAIDE_AGY_BIN``, PATH,
    fallbacks), in the same directory and with the same limits:
    * ``codex``: ``codex exec --model <first Luna in the cached catalog,
      else gpt-6-luna> -c model_reasoning_effort=low -c
      model_instructions_file=cleanup-prompt.md -c features.shell_tool=false
      -c features.unified_exec=false -c features.hooks=false -c
      web_search=disabled --sandbox read-only --skip-git-repo-check
      --ephemeral --ignore-user-config --ignore-rules --json -``, transcript
      on stdin. ``codex login status`` runs first, inside the same 20 s
      budget: signed out is ``cleanup_failed`` at once. Only a run that
      exits 0 after ``turn.completed`` counts as a cleanup.
    * ``antigravity``: ``agy --model <first Gemini Hydrogen on low
      thinking in the cached list, else the first Gemini Flash on low, else
      the Hydrogen or Flash on the lowest thinking listed, else any other
      Gemini on low, else gemini-4-hydrogen-low> --input-format
      stream-json --output-format stream-json --disable-slash-commands
      --settings antigravity-settings.json``. The settings file sets
      ``toolPermission: strict``, so headless ``agy`` denies every tool.
      The rules and the transcript go in one stream-json user message on
      stdin (``agy`` has no system-prompt option). Antigravity keeps the
      run in its own local conversation history. When ``agy`` rejects the
      model as unknown, the cleanup runs once more, inside the same 20 s
      budget, with a pick from the ``Available models:`` list in that
      error.
  * Errors keep their codes; ``message`` names the CLI.
    ``cleanup_outdated`` also covers a Codex that rejects a flag or
    ignores ``model_instructions_file``, and an ``agy`` that rejects a
    flag; the hint is ``codex update`` / ``agy update``. An ``agy`` turn
    that tried a tool is ``cleanup_failed``.
  * Golden fixtures: every ``VoiceCleanupRequest.json`` case carries
    ``kind``; the ``voice_capability`` case carries ``cleanup_kinds``.

### Delta 2026-10-19: Claude focus view toggle

Additive delta within proto-v7 (2026-10-19, Claude focus view toggle): **additive optional field, no version bump.** ``claude_options`` gains ``focus_mode`` — bool or null, default ``null``.

The agent merges it into the session's single ``--settings`` source as Claude Code's ``viewMode`` setting:

| ``focus_mode`` | ``viewMode`` result |
|----------------|---------------------|
| ``true`` | ``"focus"`` |
| ``false`` | ``"default"`` — explicit, so a sticky host-side ``/focus`` cannot keep a session in focus view after the user turned the toggle off; it also overrides a host ``verbose: true`` |
| ``null`` / absent | no ``viewMode`` key |

* An unknown top-level settings key raises no startup dialog (verified with ``claude --settings <f> doctor`` on 2.1.303), so the merged hooks file stays safe on CLIs predating ``viewMode``.
* All three clients surface it as a **Focus view** toggle (default on, remembered per Claude / Auto Scan bucket) and always send a concrete bool.
* Old client + new agent therefore keeps the pre-change behaviour; new client + old agent is a no-op (the old agent ignores the unknown key).
* The relay forwards ``claude_options`` opaquely, so ``central_server`` is untouched.
* Fixtures ``tests/protocol_fixtures/dto/agent/{ClaudeOptionsModel,CreateSessionRequest,StartScanRequest}.json`` carry it.

### Delta 2026-10-17: host path suggestions

Additive delta within proto-v7 (2026-10-17, host path suggestions): **one additive REST route, one additive capability key, no version bump.** Backs folder suggestions under the workspace form's Path field and the new-session wizard's one-off custom path, on both transports byte-identically (the relay forwards it through the ``/proxy`` catch-all; no ``central_server`` change).

* ``GET /api/fs/dirs?path=<dir>[&q=<substring>]`` answers ``FsDirsResponse {"path", "dirs", "truncated"}``: the names (not paths) of ``path``'s subdirectories — symlinks to directories included, dot directories included, sorted case-insensitively. ``path`` is expanded with ``expanduser`` and must then be absolute; the response echoes the expanded directory so a client completing ``~/co`` writes back an absolute path.

  ``q`` keeps only names containing it case-insensitively.

* One ``scandir`` per call, no recursion, stopped at 5 000 entries scanned, 1 000 names returned or 250 ms — ``truncated: true`` then means the list is partial: a client must not filter it locally as complete and re-asks with ``q`` set to what the user typed.

  Scans run on a private two-thread pool, and the agent answers ``503`` if a scan has not finished within 1 s — a hung network mount can pin at most those two threads, and stalls the relay tunnel's reader (which awaits each proxied request) for at most 1 s per call.

**Errors** carry ``{"detail": <str>}``:

| Status | Cause |
|--------|-------|
| ``400`` | Empty, relative or malformed ``path``. |
| ``404`` | Missing or not a directory. |
| ``403`` | Permission denied (including macOS privacy-protected folders). |
| ``503`` | Timed out. |

Clients treat every error as "no suggestions".

* ``GET /api/version`` ``capabilities`` gains ``"fs": {"dirs": true}``; clients offer suggestions only when it is ``true``.

* ``capabilities.fs.windows_paths`` is ``true`` on a Windows host, where the echoed ``path`` also has every ``/`` rewritten to ``\``: clients word the browse hint for drive letters and show picked folders with a ``\`` separator. Absent (an older agent) reads as ``false``.

* Clients fetch each directory once, filter locally while the user types within it, and cache listings per agent for 30 s.

### Delta 2026-10-14: on-PC voice input

Additive delta within proto-v7 (2026-10-14, on-PC voice input — the agent half, #736; the Android/iOS/web half is #737): **eight additive REST routes, one additive event, one additive capability key, no version bump.**

Speech-to-text runs on the agent's PC (NVIDIA Parakeet TDT 0.6B v3 int8 through sherpa-onnx, CPU only) in a helper process that starts on the first dictation and exits after 3 idle minutes.

It is opt-in: nothing is downloaded or started until a client (or ``mobaide-agent voice install``) enables it, and agent updates never fetch the model.

Both transports answer byte-identically. The relay runs ``/api/voice/*`` requests off the tunnel reader, so a waiting ``finish`` never stalls other sessions.

#### Voice capability key

``GET /api/version`` ``capabilities.voice`` = ``{"dictation": true, "sample_rate": 16000, "max_seconds": 120, "max_chunk_bytes": 65536}`` whenever the agent build supports voice, whatever the install state. Clients offer voice only when the key is present.

#### Voice status response

``GET /api/voice/status`` → ``VoiceStatusResponse {"state", "enabled", "repairing", "model": {"id", "name", "languages", "download_bytes", "disk_bytes", "ram_bytes", "notice"}, "progress": {"done_bytes", "total_bytes"} | null, "host": {"ram_total_bytes", "disk_free_bytes", "cpu_count", "recommendation", "reasons": [{"code", "message"}]}, "speed_factor", "error": {"code", "message"} | null}``, every key always present.

| Field | Notes |
|-------|-------|
| ``state`` | An open vocabulary (clients treat an unknown value as unavailable). Values are listed below. |
| ``repairing`` | True while voice is enabled with its verified model in place and only the runtime is missing or has not yet passed the self-test with it. The agent re-fetches the ~15 MB runtime by itself after a Python upgrade. Clients label that progress as an update, not a first install. |
| ``model.languages`` | ISO 639-1 codes (25 European; no ja/zh/ko/ar/hi/tr). |
| ``model.notice`` | The model's attribution and license text (CC BY 4.0 for Parakeet), shown by clients next to the model. |
| ``speed_factor`` | Seconds of speech per second of transcription, from the self-test. Set only while ``ready``. |
| ``host.recommendation`` | ``ok``, ``low_resources`` or ``unsupported`` (see below). |
| ``host.reasons[].code`` | Open vocabulary. ``message`` is display text. |

**``state`` values:**

* ``unsupported`` — no runtime for this OS, CPU or Python.
* ``not_installed`` — the default: voice is off.
* ``queued`` — another Mobaide process (e.g. ``mobaide-agent voice install``) holds the install lock.
* ``downloading``
* ``verifying`` — final checks plus a self-test transcription.
* ``ready`` — needs the files and a passed self-test. A repair whose self-test fails reads ``failed`` with ``selftest_failed``, and a retry runs the self-test again.
* ``failed`` — ``error`` is set until a retry. An install whose process died before it finished reports ``failed`` with ``interrupted``.

While ``queued``, the agent re-publishes ``voice.changed`` from disk every 2 s while the other process runs and once it ends. Agents older than that publish nothing for it, so clients also poll ``GET /api/voice/status`` every few seconds while ``queued``.

**``host.recommendation`` values:**

| Value | Meaning |
|-------|---------|
| ``ok`` | No warning. |
| ``low_resources`` | Warn first; the user may still enable. ``reasons`` carry ``low_ram`` under 11.5 GiB, ``low_cpu`` under 4 logical CPUs, ``low_disk`` under 2 GiB free. |
| ``unsupported`` | ``reasons`` carry ``python_unsupported``, ``platform_unsupported``, ``libc_unsupported``, ``disk_insufficient``. |

#### Voice install, cancel and remove

* ``POST /api/voice/install`` ``{"model_id"?}`` enables voice, or retries a ``failed`` install; it is a no-op once ``ready``.
* ``POST /api/voice/install/cancel`` cancels an install.
* Both answer the status at once; progress arrives as events.
* While an install, cancel or remove runs, new dictations are refused with ``409 voice_not_ready``.
* ``DELETE /api/voice/model`` turns voice off and deletes the model and runtime.
* Cancel deletes what was fetched and turns voice off (a ``ready`` install is left alone).
* While ``repairing``, cancel only stops the runtime download. The model stays, voice stays enabled, and the status turns ``failed`` with ``interrupted`` so a retry fetches just the runtime. ``DELETE /api/voice/model`` is the only route that deletes the model.
* A ``failed`` install keeps its partial files and a retry resumes them; an agent restart mid-download resumes by itself.

Install refusals:

| Refusal | Cause |
|---------|-------|
| ``409 voice_unsupported`` | — |
| ``409 install_in_progress`` | Another process holds the lock, or another model is installing. |
| ``409 files_in_use`` | — |
| ``422 unknown_model`` | — |
| ``500 storage_error`` | — |

``error.code`` is open: ``network``, ``http_error``, ``hash_mismatch``, ``size_mismatch``, ``disk_full``, ``io_error``, ``selftest_failed``, ``interrupted`` (a CLI install stopped with Ctrl-C), ``storage_error``, ``internal_error``.

#### Voice status event

Event ``voice.changed`` on the agent events channel (both transports, and in the connect-time snapshot of each): the full ``VoiceStatusResponse``, throttled to 2/s while downloading; state changes go out at once.

#### Voice dictation

1. **Open.** ``POST /api/voice/dictations`` ``{"session_id"?}`` → ``VoiceDictationResponse {"dictation_id", "sample_rate", "max_seconds", "max_chunk_bytes"}``. ``session_id`` is reserved for repository hotwords and unused today.
2. **Upload audio.** ``POST /api/voice/dictations/{id}/audio`` ``{"seq", "pcm16_b64"}`` uploads 16 kHz mono little-endian PCM16, at most ``max_chunk_bytes`` raw per chunk (~87 KB of base64, far below the tunnel's 4 MiB frame cap) → ``{"seq", "duration_ms"}``.
    * ``pcm16_b64`` is standard padded base64 with no line breaks (Android: ``Base64.NO_WRAP``).
    * ``seq`` starts at 0 and **one audio request is in flight per dictation**.
    * A resent ``seq`` is acknowledged without being appended twice.
3. **Finish.** ``POST /api/voice/dictations/{id}/finish`` ``{"last_seq"}`` → ``VoiceDictationResultResponse {"dictation_id", "state", "text", "duration_ms"}``.
    * ``last_seq`` is the highest ``seq`` the agent **accepted** (answered 200; a chunk refused with 4xx, e.g. the one that hit ``too_long``, does not count), ``-1`` when none was.
    * The result is ``done`` with the transcript, or ``transcribing`` after a 20 s wait (under the relay's 30 s proxy timeout). In that case call ``finish`` again; it is idempotent and the result is kept for 2 minutes.
4. **Abort.** ``DELETE /api/voice/dictations/{id}`` aborts (204, idempotent).

Pause-delimited segments are transcribed while audio is still arriving, so ``finish`` normally waits only for the last one.

Refusals have the shape ``{"detail": {"code", "message", …}}``:

| Refusal | Cause |
|---------|-------|
| ``409 voice_not_ready`` | — |
| ``409 voice_busy`` | Two dictations already open or still transcribing. The relay also answers ``503 voice_busy`` past 32 voice requests in flight. |
| ``404 dictation_not_found`` | Unknown, aborted, idle for 60 s, or open for over 5 minutes. |
| ``409 seq_gap {"expected_seq"}`` | Also from ``finish`` while an earlier chunk is missing. |
| ``409 dictation_finished`` | — |
| ``409 too_long {"max_seconds"}`` | — |
| ``413 chunk_too_large {"max_chunk_bytes"}`` | — |
| ``422 bad_audio`` | — |
| ``503 transcription_failed`` | Latched per dictation: once the model fails to load or a segment fails for good, every later ``audio`` and ``finish`` call answers it. A client learns of it while still recording; a retry needs a new dictation. |

Clients put the transcript in the composer for review and never send it automatically. Audio stays in memory and is never logged; the auto-updater defers its restart while a dictation is open.

#### Voice golden fixtures

* Golden fixtures under ``tests/protocol_fixtures/dto/agent/``: ``VoiceStatusResponse``, ``VoiceInstallRequest``, ``VoiceDictationCreateRequest``, ``VoiceDictationResponse``, ``VoiceDictationAudioRequest``, ``VoiceDictationAudioResponse``, ``VoiceDictationFinishRequest``, ``VoiceDictationResultResponse``, plus a ``voice_capability`` case in ``VersionInfoResponse.json``.
* ``voice/pcm16_chunks.json`` pins the client side of the audio format — chunk size, little-endian PCM16, padded base64 without line breaks, and the Float32→PCM16 rule — for all three clients and the agent's decoder.

### Delta 2026-09-21: in-session conflict resolver

Additive delta within proto-v7 (2026-09-21, in-session conflict resolver — read a conflicted file, write its resolution, take one side, rebuild the conflict): **four additive REST routes, one additive status field, one additive capability key, no version bump.** Session-scoped next to the rebase routes, both transports byte-identical.

Every route names exactly one repo-relative ``path`` and acts on it only while the index holds it unmerged under that exact name — a literal pathspec still matches by directory prefix, so the stages are compared byte for byte; that check is what bounds the write route to a file git itself reports as conflicted.

``ours`` is index stage 2 and ``theirs`` stage 3: during a rebase, the branch being rebased onto (plus the commits already replayed) and the commit being replayed.

#### Conflict read route

``GET /api/sessions/{session_id}/git/conflict?path=`` answers ``GitConflictResponse {"path", "code", "state", "kind", "content", "token", "markers", "has_base", "ours": {"label", "present"}, "theirs": {"label", "present"}, "byte_limit"}``.

* ``code`` is the porcelain pair (``UU`` ``AA`` ``DU`` ``UD`` ``DD`` ``AU`` ``UA``).
* ``present`` is false for a side that deleted the file or never had it.
* ``kind`` is an open vocabulary — clients treat an unknown value as "not editable here" (values below).
* Only ``text`` carries ``content`` — LF line endings, BOM stripped — and ``token``, the SHA-256 of the file's bytes as read.
* ``markers`` counts lines starting with ``<<<<<<<``.
* ``has_base`` tells that the file holds ``|||||||`` sections (diff3 style).
* ``label`` names a side for the user and is nullable. While ``rebasing``, ``ours`` is the ``onto`` branch (else its short oid) and ``theirs`` is ``<short_oid> <subject>`` of the stopped commit; while ``merging``, the current branch and ``MERGE_HEAD``.
* Clients never print "ours"/"theirs" and never read the label text inside the markers, which ``restore`` rewrites.

| ``kind`` | Meaning |
|----------|---------|
| ``text`` | Editable; the only kind that carries ``content`` and ``token``. |
| ``too_large`` | Over ``byte_limit``, 256 KiB. The file travels whole inside one tunnel frame, ``json.dumps`` escapes non-ASCII up to 6x, and a frame over the 4 MiB cap closes the tunnel for every session. |
| ``binary`` | A NUL byte. |
| ``encoding`` | Not UTF-8 |
| ``missing`` | — |
| ``symlink`` | — |
| ``submodule`` | — |
| ``unsupported`` | A directory in the file's place. |

Refusals: ``409 not_conflicted`` (message = the path) when the path is not unmerged; ``400 bad_path`` also for any ``.git`` component.

#### Conflict resolve route

``POST …/git/conflict/resolve`` with ``GitConflictResolveRequest {"path", "token", "content", "mark_resolved": true}`` replaces the file and stages it.

Under the per-toplevel lock, the checks run in this order:

1. ``not_conflicted``.
2. ``409 unsupported`` for a submodule or symlink entry.
3. ``409 file_changed`` unless ``token`` matches the file on disk — Claude or the user may be editing it in the terminal — or the file already holds exactly the bytes this request would write (a retry after a lost answer or a failed ``git add``, which skips the write and still runs ``git add``).
4. An atomic replace (exclusive temporary beside the file, its permission bits kept, no symlink followed at any level; ``409 file_busy`` when the platform refuses the rename) and ``git add``.

* The file's own line-ending and BOM convention is re-applied from the bytes on disk (a file mixing endings gets its dominant one), since ``core.safecrlf`` would refuse an LF rewrite of a CRLF file.
* With ``mark_resolved`` a ``content`` still holding a ``<<<<<<<`` / ``>>>>>>>`` line is ``409 conflict_markers`` before anything is written.
* ``mark_resolved: false`` is a draft — it writes the file, markers included, and leaves the path unmerged.
* ``content`` is validated by the service, not the schema (a ``422`` echoes its input): ``400 too_large`` over ``byte_limit`` — measured on the request's LF text and again on the bytes that would land on disk, since CRLF and a BOM grow it — and ``400 bad_content`` for a NUL or an unencodable string.

#### Conflict take route

``POST …/git/conflict/take`` with ``GitConflictTakeRequest {"path", "side": "ours" | "theirs"}`` makes the path look like one side and marks it resolved — the only resolution for a ``kind`` that is not ``text``.

A side that is ``present`` runs ``git checkout --<side>`` and ``git add``; an absent side resolves by removal, which is how a modify/delete conflict is settled as "delete": the agent unlinks the file itself without following a symlink and then drops the index entry with ``git rm --cached`` — plain ``git rm`` unlinks by path and would follow a symlinked parent directory out of the repository.

The choice is read from the index stages, never from git's wording. ``409 unsupported`` for a submodule, a directory in the file's place, a symlink (or non-directory) where a parent directory should be, or a file the no-follow walk cannot reach; ``409 file_busy`` when the platform refuses the unlink.

#### Conflict restore route

``POST …/git/conflict/restore`` with ``GitConflictRestoreRequest {"path", "style": "merge" | "diff3", "token"}`` runs ``git checkout --merge --conflict=<style>``: it rebuilds the markers of a file still in conflict (discarding edits made to it — ``diff3`` adds the original lines), or of a path in ``resolved_paths``. ``--conflict`` is always explicit, so ``merge.conflictStyle`` never decides.

Git labels the rebuilt markers ``ours`` / ``theirs``, which reads backwards during a rebase, so the agent then swaps those two labels for the sides' names (best effort; ``||||||| base`` stays).

``409 not_restorable`` unless the path is unmerged with both sides present or listed in ``resolved_paths`` — on any other path ``checkout --merge`` silently overwrites the working file from the index, so this guard is a safety check. An optional ``token`` adds the ``file_changed`` check.

#### Status field resolved_paths

``GitStatusResponse`` gains top-level ``resolved_paths`` (default ``[]``, at most 200): paths marked resolved during the operation in progress whose conflict git can still rebuild, read from the index's resolve-undo records.

Listing rules:

* Listed only while ``repo.state`` is ``merging``, ``cherry_picking`` or ``reverting``, or ``rebasing`` with ``repo.rebase.stopped_on`` set — the stops whose own index rewrite cleared every older record.
* The records outlive a finished rebase or merge and a pick already committed, so a ``bisecting`` (or ``clean``) repository, a ``git am`` session and a rebase stopped on ``exec`` or ``break`` would offer a conflict nobody is in.
* Only with both sides recorded (``checkout --merge`` cannot rebuild a modify/delete conflict).
* Never for a submodule (git cannot merge a gitlink back into markers).
* Never while unmerged again, and only while "ours" is still ``HEAD``'s blob for the path.

It is a top-level list rather than an entry group because a resolution equal to ``HEAD`` has no status entry at all and one that differs already has a ``staged`` row. The etag covers it.

#### Conflict mutations: shared behaviour

All three mutations refuse ``job_running`` first, share one 25 s budget across their git calls and publish ``git.changed`` whenever the file or the index may have moved — also when ``git add`` fails after the write. ``git checkout`` runs the repository's ``post-checkout`` hook and any configured filters under the agent's account, the trust boundary the rebase and stage routes already have.

#### Conflict capability key

``GET /api/version`` ``capabilities.git`` gains ``"conflicts": true`` (both transports). Clients open the resolver from a conflict row, show the *Resolved* section and word their "resolve the conflicts" hints for the app only with it; without it a conflict row keeps opening the ``HEAD`` diff and the hints keep pointing to the terminal.

#### Windows path validation

Also: ``validate_repo_path`` now rejects ``\`` and ``:`` on Windows agents (``400 bad_path`` on every session git route) — ``os.path.join`` honours the first as a separator and the second opens an alternate data stream; git never reports either.

#### Conflict golden fixtures

Golden fixtures: new ``tests/protocol_fixtures/dto/agent/{GitConflictResponse,GitConflictResolveRequest,GitConflictTakeRequest,GitConflictRestoreRequest}.json``; ``GitStatusResponse.json`` gains ``resolved_paths`` on every case and a ``rebasing_with_resolved_paths`` case.

### Delta 2026-09-21: workspace Git remote delete

Additive delta within proto-v7 (2026-09-21, workspace Git management — delete remote branches, remove a worktree and keep its branch): **one widened request enum, six additive per-item error codes, one additive capability key, no version bump.** Same workspace-scoped ``POST /api/projects/{name}/git/items:delete``, both transports byte-identical (the relay already validates the body with ``GitDeleteRequest``).

#### Remote-branch delete items

``GitDeleteItem.kind`` accepts ``remote_branch`` again, with the row's ``branch`` (``<remote>/<name>``) verbatim; ``force`` does not apply.

The agent answers per item:

* ``invalid`` for a missing or NUL-bearing ``branch``.
* ``not_found`` unless it is one of the rows ``GET /items?remote=true`` lists (a configured remote, not the ``<remote>/HEAD`` symref).
* ``error`` unless the remote's fetch refspecs map the tracking ref back to exactly one ``refs/heads/`` branch (a name-based guess would delete the wrong branch under a custom refspec).
* ``error`` for every item of a remote whose configured push destinations — every ``remote.<r>.pushurl``, else every ``remote.<r>.url`` — are not exactly its one ``remote.<r>.url`` (the row describes the fetch side; a push to another repository would delete there and still report success).

The raw config strings are compared: a ``pushurl`` naming the same repository in another URL form is refused too, while ``url.<base>.pushInsteadOf`` rewrites are not checked, so an https-fetch / ssh-push setup written that way keeps working.

The survivors go out as one ``git push --porcelain -- <remote> :refs/heads/<name>…`` per remote, the remotes in parallel with the batch's local deletes, under the fetch/pull/push jobs' never-prompt environment and a 20 s budget (inside the relay's 30 s). Hooks run.

Result mapping:

* A ``-`` ref line is ``ok`` (git drops the tracking ref; a branch already gone on the remote reports the same and clears the stale ref).
* A ``!`` line is ``rejected``, or ``hook_failed`` for a declining remote hook, with git's summary as ``error_detail``.
* A ref git never reported on takes the jobs' classifier, narrowed to ``auth_required`` / ``network`` / ``remote_not_found`` / ``rejected`` / ``hook_failed`` (else ``error``), and a timeout is ``git_timeout``.

These codes never fail the batch: ``results`` stays one entry per request item, in request order. No busy guard (no worktree is touched). Each success is audited (``audit.git.delete``, ``kind=remote_branch``) and any success publishes ``git.changed``.

#### Remove worktree and keep branch

An ``orphan_worktree`` item removes only the worktree at ``worktree_path`` whatever row it came from, so clients send it for a ``branch_with_worktree`` row's *Remove worktree* action and the branch survives as a ``branch_only`` row. *Delete* on that row keeps removing both.

#### Delete-remote capability key

``GET /api/version`` ``capabilities.git`` gains ``"delete_remote": true`` (both transports). Clients offer delete on ``remote_branch`` rows only behind it — an older agent answers ``422`` for the whole batch — and confirm a batch holding remote rows before it enters the undo window. *Remove worktree* needs no gate.

#### Git screen folder tree

Clients render the Git screen's rows as a folder tree: a branch name splits on ``/`` (a remote row under a top folder named by its ``remote``), folders first then rows, each A→Z by lowercased UTF-16 code units with the raw name as tiebreak; ``orphan_worktree`` rows follow the local tree by path. The New-branch start-point and rebase ``onto`` pickers use the same order.

Presentation only — the wire order of ``GET /items`` is unchanged.

### Delta 2026-09-17: in-session git rebase

Additive delta within proto-v7 (2026-09-17, in-session git rebase — start, continue, skip, abort, and Mark resolved): **four additive REST routes, one additive status field, one additive stage refusal, two additive capability keys, no version bump.** A rebase is a working-tree operation, so it lives on the session-scoped prefix next to the mutations, both transports byte-identical.

#### Rebase start route

``POST /api/sessions/{session_id}/git/rebase`` with ``GitRebaseRequest`` ``{onto}`` runs ``git rebase --no-autostash --end-of-options <onto>``.

Guards, in order: ``409 unknown_ref`` (message = ``onto``) for a ``-``-leading or NUL-carrying ref, then ``job_running``, then under the per-toplevel lock ``operation_in_progress`` (message = the state) unless the state is ``clean``, ``no_head`` on an unborn branch, and ``unknown_ref`` when ``rev-parse -q --verify --end-of-options <onto>^{commit}`` fails.

Whether the tree is too dirty to start is git's own call (``dirty_worktree``: staged or unstaged changes to tracked files, or an untracked file the checkout would overwrite); ``--no-autostash`` keeps ``rebase.autoStash`` from stashing around it. An empty ``onto`` is a ``422``.

The clients' branch pickers send fully qualified refs (``refs/heads/<name>``, ``refs/remotes/<remote>/<name>``) so a tag of the same name cannot shadow the branch; a typed ref goes as entered.

#### Rebase continue, skip and abort routes

| Route | Runs | Notes |
|-------|------|-------|
| ``POST …/git/rebase/continue`` (no body) | ``git rebase --continue`` | Refused with ``409 unmerged`` while ``ls-files -u`` lists anything. |
| ``POST …/git/rebase/skip`` | ``--skip`` | Drops the commit git stopped at (details below). |
| ``POST …/git/rebase/abort`` | ``--abort`` | Back to the branch as it was. |

All three refuse ``409 no_rebase`` (message = the state) unless the state is ``rebasing``, and ``job_running`` first.

Skip details:

* For a rescheduled ``pick``/``reword``/``edit``, which ``--skip`` alone would retry, the agent first removes that line from ``git-rebase-todo`` under git's ``.lock`` and puts it back if the skip then fails without git touching the todo.
* A held ``git-rebase-todo.lock`` is ``409 index_locked``.
* A rescheduled ``squash``/``fixup`` is left for git to retry, because dropping it would corrupt the combined commit's message.

#### Rebase response and outcomes

All four answer ``GitRebaseResponse {"outcome", "rebase", "message"}``. ``outcome`` is an open vocabulary: ``rebased`` (finished), ``up_to_date`` (a start that left HEAD where it was), ``stopped`` and ``aborted``.

``stopped`` is decided from the repository, never from git's wording (which quotes commit subjects and paths): the rebase is still in progress when git exits and the call moved it — a start always does; a continue, skip or abort did when it changed HEAD or ``REBASE_HEAD`` (the commit git stopped at), or left unmerged paths where there were none (a rescheduled pick — one an untracked file blocked — retried into a conflict).

``message`` is ``null`` while unmerged paths explain the stop, else git's own reason (an untracked file in the way of a later pick, say). ``rebase`` is the ``GitRebaseInfo`` below, set only when ``stopped``.

A call that fails without moving the rebase is a ``409`` with the fetch/pull/push jobs' classifier codes and git's explanation as ``message``: ``dirty_worktree`` (``--continue`` with unstaged changes is reported this way too, although git words it like unmerged paths), ``hook_failed`` (the ``pre-rebase`` hook refused), ``operation_in_progress``, ``index_locked``, ``git_error``.

#### Rebase editors, locking and hooks

Editors are disabled with ``GIT_EDITOR=:`` and ``GIT_SEQUENCE_EDITOR=:``, so ``--continue`` keeps the original commit message. Each call runs under the per-toplevel lock with a 25 s budget (the relay gives a proxied request 30 s); a rebase the timeout cuts off is left in progress (``504 git_timeout``) for Abort to undo.

``git.changed {project_name, toplevel, common_dir}`` is published whenever git ran, whatever it answered. Repository hooks (``pre-rebase``, ``post-checkout``, ``post-rewrite``) run under the agent's account, the same trust boundary as commit.

#### Status rebase field

``GET …/git/status`` ``repo`` gains ``rebase``: ``null`` unless the state is ``rebasing``, else ``GitRebaseInfo {"branch", "onto_oid", "onto_short_oid", "onto_ref", "stopped_on": {"oid", "short_oid", "subject"} | null, "step", "total"}`` read from git's state directory (``head-name``, ``onto``, ``msgnum``/``end`` for the merge backend, ``next``/``last`` for the apply backend) and ``REBASE_HEAD``.

``branch`` is null for a detached HEAD, ``onto_ref`` is a branch pointing at the base (a local branch first, then a remote-tracking one) or null, and every key is nullable because a rebase git was killed in need not have written every file. It stays ``null`` during a ``git am`` session, which shares ``rebase-apply``.

The etag covers it.

#### Stage refusal for conflict markers

``POST …/git/stage`` now refuses ``409 conflict_markers`` (message = the path) for an unmerged path whose working-tree file still holds a line starting with ``<<<<<<<`` or ``>>>>>>>``; staging an unmerged path is how a conflict is marked resolved. Binary files, symlinks, submodules and a deleted file (resolving by removal) are not scanned.

#### Rebase capability keys

``GET /api/version`` ``capabilities.git`` gains ``"rebase": true`` and ``"resolve": true`` (both transports).

Clients gate the terminal menu's *Rebase…* entry on ``rebase``, the Changes screen's Continue / Skip / Abort on ``rebase`` with a non-null ``repo.rebase`` — a ``rebasing`` state without it (a ``git am`` session, or an older agent) gets a banner pointing to the terminal instead — and a conflict row's *Mark resolved* action on ``resolve`` (with ``stage``); an agent without ``resolve`` would stage the markers.

#### Rebase golden fixtures

Golden fixtures: new ``tests/protocol_fixtures/dto/agent/{GitRebaseRequest,GitRebaseResponse}.json``; ``GitStatusResponse.json`` gains ``rebase`` on every repo and a ``rebasing_stopped_on_conflict`` case.

### Delta 2026-09-16: workspace Git branches

Additive delta within proto-v7 (2026-09-16, workspace Git management — remote branches, create and check out): **one additive query flag, two additive REST routes, three additive row fields, one additive row kind, one additive capability key, no version bump.** Branches are objects of the repository, not of a session, so ref management lives on the workspace-scoped prefix ``/api/projects/{name}/git`` the delete-only Git screen already used, both transports byte-identical.

#### Branch items route

``GET /api/projects/{name}/git/items?remote=true``:

* Every row now carries ``subject`` and ``committed_at`` (the tip commit's subject line and committer date as ``iso-strict``, both ``null`` when the ref has no commit).
* With ``remote=true``, the remote-tracking branches follow the local rows as ``{"kind": "remote_branch", "branch": "<remote>/<name>", "remote": "<remote>", "is_current": false, …}``. ``<remote>/HEAD`` symrefs are skipped, as are refs under a name that matches no configured remote; ``remote`` is resolved by the longest configured remote name because both halves may contain ``/``.
* The flag exists so clients that predate the kind never receive a row they would offer for delete; the new clients always send it and an older agent ignores it.
* ``remote`` is parsed as a pydantic bool on both transports (``true/t/yes/y/on/1`` and their negatives; anything else is ``422``).

#### Branch create route

``POST /api/projects/{name}/git/branches`` ``{"name", "start_point"?, "checkout"?: false}`` → ``GitBranchResponse {"branch", "checked_out", "created": true}``. ``git branch -- <name> <start_point|HEAD>``; ``checkout: true`` runs ``git switch -c <name> -- <start_point>`` under the checkout guards below.

The agent rejects an empty or > 255-byte name, a leading ``-``, ``HEAD``, ``@`` and any ``@{`` itself (``check-ref-format --branch`` expands revision syntax rather than refusing it), then asks ``git check-ref-format --branch``: ``400 bad_branch_name``.

``409 exists`` when ``refs/heads/<name>`` resolves, ``409 unknown_start_point`` (message = the start point) when ``rev-parse --verify --end-of-options <start>^{commit}`` fails.

A start point naming a local or remote-tracking branch is resolved as that branch (``refs/heads/…`` first, then ``refs/remotes/…``), so a tag of the same name cannot make it ambiguous; the item rows list local branches by their exact name (``%(refname:lstrip=2)``). Tracking follows git's own ``branch.autoSetupMerge``.

#### Checkout route

``POST /api/projects/{name}/git/checkout`` ``{"ref", "force"?}`` → ``GitBranchResponse {"branch", "checked_out": true, "created"}``.

``ref`` is a row's ``branch`` verbatim: a local branch runs ``git switch --no-guess -- <ref>`` in the workspace root; a remote-tracking ``<remote>/<short>`` switches to the local ``<short>`` when it exists, else creates it tracking the remote (``git switch --no-guess --track -c <short> -- <remote>/<short>``, ``created: true``); anything else is ``404 {"detail": {"code": "ref_not_found"}}`` (detached checkouts are out of scope; ``400 bad_ref`` for an empty or ``-``-leading ref).

#### Checkout guards

Checkout guards, all ``409``:

* ``job_running`` (message = job id) while a fetch/pull/push job owns the repository — asked first, before queuing on the per-toplevel lock, so a running job's whole duration is never awaited only to be refused.
* Then, once queued, the workspace-git ``{"detail": {"busy_by": [...]}}`` shape when a session or auto-scan item works in the workspace root. A holder counts when its realpath-normalised cwd is the root or lies below it and not inside a linked worktree, so a session in a sub-folder blocks and a session in a linked worktree does not.
  ``force: true`` (on ``POST /checkout`` and on ``POST /branches`` with ``checkout``; default ``false``) skips only this guard. Clients send it after the user confirms the soft "Workspace folder in use" prompt. An agent older than the field ignores it and answers ``busy_by`` again; clients then ask the user to update the agent. Additive, no version bump.
* ``operation_in_progress`` (message = ``merging`` / ``rebasing`` / ``cherry_picking`` / ``reverting`` / ``bisecting``).
* ``dirty`` and ``checked_out_elsewhere`` (message = the worktree path) are git's own refusals classified from stderr. ``git switch`` carries unrelated local changes along and only refuses an overwrite, so a modified tree does not by itself block a checkout.

The mutation floor (``git_too_old`` below 2.26), ``not_a_repo``, ``bare_repository``, ``unsafe_directory``, ``cwd_missing`` (400), ``git_unavailable`` (503), ``git_timeout`` (504, 15 s) and ``git_error`` (500) are the session vocabulary. Clients read ``detail.busy_by`` first, then ``detail.code``.

Both routes serialise under the worktree manager's per-workspace lock *and* the session mutations' per-toplevel lock, audit (``audit.git.branch.created`` / ``audit.git.checked_out``) and publish ``git.changed {project_name, toplevel, common_dir}``.

#### Branches capability key

``GET /api/version`` ``capabilities.git`` gains ``"branches": true`` (both transports). Clients gate the Git screen's New branch and Check out actions and the terminal menu's *Branches…* entry (a link to the workspace Git screen, only for a session with a ``project_name``) on it; the remote rows need no gate because the flag is sent regardless.

#### GitDeleteItem kind narrowing

``GitDeleteItem.kind`` is narrowed to the three deletable kinds, so a ``remote_branch`` row in a delete batch is a ``422``.

#### Branch golden fixtures

Golden fixtures: ``GitItem.json`` gains ``subject`` / ``committed_at`` and a ``remote_branch`` case; new ``tests/protocol_fixtures/dto/agent/{GitBranchCreateRequest,GitCheckoutRequest,GitBranchResponse}.json``.

### Delta 2026-09-15: in-session git fetch/pull/push jobs

Additive delta within proto-v7 (2026-09-15, in-session git fetch/pull/push jobs): **five additive REST routes + two additive event types + three additive capability keys, no version bump.** Network git operations can outlast the relay's 30 s proxied-request budget and need progress, so they run as agent-side **jobs**: the route answers at once with a snapshot and the work continues in a background task that reports over the agent events channel.

Same session-scoped prefix, both transports byte-identical.

#### Fetch route

``POST /api/sessions/{session_id}/git/fetch`` (no body) runs ``git fetch --progress --prune <remote>`` — the branch's upstream remote, else ``origin``, else the only (first listed) remote.

#### Pull route

``POST …/git/pull`` with ``GitPullRequest`` ``{mode: "ff_only" | "rebase" | "merge"}`` (optional, default ``ff_only``; an empty body is accepted) runs ``git pull --progress --no-stat`` plus ``--ff-only`` / ``--rebase`` / ``--no-rebase --no-edit``. Clients start with ``ff_only`` and offer the two history-rewriting modes only as a confirmed follow-up to ``not_fast_forward``.

#### Push route

``POST …/git/push`` with ``GitPushRequest`` ``{force: false}`` (optional) runs ``git push --progress``, with ``--force-with-lease`` only when ``force`` is true (clients confirm first, and offer it only as a follow-up to a push that failed with ``not_fast_forward`` or ``rejected``) and ``--set-upstream <remote> <branch>`` when the branch has no upstream configured (remote = ``branch.<name>.pushRemote`` / ``remote.pushDefault`` / ``branch.<name>.remote``, else ``origin``, else the only remote).

A branch whose upstream is configured but whose remote-tracking ref is gone (the remote branch was deleted, then pruned; the status reports ``upstream`` without ``ahead``/``behind``) is pushed as ``<remote> refs/heads/<branch>:<branch.<name>.merge>``, recreating that branch — never as a new one. Plain ``git push`` is never used to publish a branch.

#### Job start response and error codes

Every start route answers ``200`` ``GitJobResponse`` ``{job_id, session_id, op: fetch | pull | push, status: running | done, phase, percent, line, ok, error_code, message}`` — every key always present.

* ``phase`` is git's own progress label with any ``remote: `` prefix stripped (``Counting objects``, ``Writing objects``, ``Receiving objects``, ``Resolving deltas``, ``Rebasing``…).
* ``percent`` is the per-phase 0–100 (it resets at each phase — clients label the bar with ``phase`` and never animate the width).
* ``line`` is the latest stderr line (≤ 200 chars).
* ``ok`` / ``error_code`` / ``message`` stay ``null`` until ``status`` is ``done``.
* ``message`` (≤ 500 chars) is the last meaningful output line on success (``443f30d..9419146 main -> main``, ``Everything up-to-date``, ``Fast-forward``, ``Already up to date.``) and git's own error line(s) on failure.

``error_code`` is an **open** vocabulary (clients render an unknown code from ``message``):

| Code | Meaning |
|------|---------|
| ``cancelled`` | — |
| ``git_timeout`` | — |
| ``auth_required`` | Git could not obtain credentials. ``GIT_TERMINAL_PROMPT=0``, ``GIT_ASKPASS=""``, ``SSH_ASKPASS_REQUIRE=never`` and ``GCM_INTERACTIVE=never`` guarantee nothing ever waits for a person at the host; a credential helper or ``ssh-agent`` there is the only fix. |
| ``network`` | — |
| ``remote_not_found`` | — |
| ``not_fast_forward`` | The branch is behind the remote: an ``ff_only`` pull on diverged branches, or a push the remote refused as ``non-fast-forward`` / ``fetch first``. Clients offer *Pull with rebase* / *Pull with merge*, and after a push also *Force push (with lease)*. |
| ``rejected`` | Any other push refusal — a stale lease, ``[remote rejected]``. Clients offer only the lease push. |
| ``conflicts`` | The merge or rebase stopped; the repository is now ``merging`` / ``rebasing`` and the Changes list shows the conflicts group. |
| ``dirty_worktree`` | — |
| ``unmerged`` | — |
| ``operation_in_progress`` | — |
| ``no_upstream`` | — |
| ``no_remote`` | — |
| ``detached_head`` | — |
| ``no_head`` | No commits yet. |
| ``hook_failed`` | — |
| ``index_locked`` | — |
| ``git_error`` | — |

#### Job status and cancel routes

``GET …/git/jobs/{job_id}`` → the current ``GitJobResponse`` (finished jobs stay readable for 10 minutes, at most 100 of them); ``POST …/git/jobs/{job_id}/cancel`` kills the whole git process tree and answers the snapshot once the job settled: ``error_code: cancelled`` unless git had already finished successfully before the cancel arrived, in which case the real outcome (``ok: true`` and git's summary) is reported because the remote or worktree may already have moved; a no-op on a finished job.

Both answer ``404 {"detail": {"code": "job_not_found"}}`` for an unknown id — a coded detail, unlike the string detail of a missing session — and the id is looked up agent-wide (any session may read a job it learned of through ``job_running``).

#### Job events

Events on the agent events channel (both transports; the relay stays opaque): ``git.job.progress`` carries the full ``GitJobResponse`` with ``status: running`` — once immediately when the job is accepted (even before the HTTP answer reaches the caller, so every viewer of the session can adopt a job another client started), then at most **four per second per job**, newest counters winning; because every frame is the whole state a client that misses one loses nothing.

``git.job.done`` carries the final snapshot exactly once, and is followed by ``git.changed`` ``{project_name, toplevel, common_dir}`` after **every** job, successful or not (refs and worktree may have moved either way).

Clients treat the events as the fast path and ``GET …/jobs/{job_id}`` as the source of truth: while a job is active and the screen is visible they poll it every 3 s, and a ``running`` snapshot never overwrites a ``done`` one.

#### One job per repository

One job per repository toplevel: a second start answers ``409 {"detail": {"code": "job_running", "message": "<active job id>"}}``, and so do ``stage`` / ``unstage`` / ``discard`` / ``commit`` while a job owns that toplevel (the job holds the per-toplevel lock for its whole run, so a commit that already held it finishes first, and a write that arrives later is refused rather than queued behind the job's 120 s budget).

The other start-time refusals are the mutation ones — ``404`` session / ``503 git_unavailable`` / ``400 cwd_missing`` / ``422`` / ``409 not_a_repo | bare_repository | unsafe_directory | git_too_old`` — everything after acceptance is reported through the job's ``error_code``.

#### Fetch/pull/push capability keys

``GET /api/version`` ``capabilities.git`` becomes ``{"changes": true, "stage": true, "discard": true, "commit": true, "fetch": true, "pull": true, "push": true}`` (both transports). Clients show the terminal menu's *Fetch / Pull / Push…* entry and the Changes screen's Sync button when any of the three keys is true and gate each action on its own key.

#### Job bounds

Bounds: the network command has 120 s and a 1 MiB stdout cap (progress is on stderr and is streamed, not retained — the runner keeps the first 64 KiB of stderr and the classifier reads the job's own tail of the last 50 ordinary lines).

The pre-steps (``symbolic-ref``, ``rev-parse``, ``remote``, ``for-each-ref``) have 5 s each. The agent's shutdown cancels running jobs.

#### Job golden fixtures

Golden fixtures ``tests/protocol_fixtures/dto/agent/{GitPullRequest,GitPushRequest,GitJobResponse}.json`` pin the three shapes.

### Delta 2026-09-14: in-session git mutations

Additive delta within proto-v7 (2026-09-14, in-session git mutations): **four additive REST routes + one additive read route + three additive capability keys, no version bump.** The agent mutates the staged set of the directory a session was spawned in (same session-scoped prefix, both transports byte-identical).

#### Stage route

``POST /api/sessions/{session_id}/git/stage`` with ``GitPathsRequest`` ``{paths: [..]}`` (1–5 000 repo-relative paths exactly as ``status`` reported them; a renamed entry lists both ``path`` and ``orig_path``) runs ``git add -A`` limited to those paths — modifications, deletions, type changes and untracked files alike — and answers ``GitMutationResponse`` ``{ok: true}``.

#### Unstage route

``POST …/git/unstage`` (same body) runs ``git reset -q`` on the paths (not ``restore --staged``, which cannot resolve ``HEAD`` on a branch with no commits yet); a staged rename is undone only when both of its paths are sent.

#### Discard route

``POST …/git/discard`` with ``GitDiscardRequest`` ``{paths, scope: "unstaged" | "untracked"}`` throws working-tree changes away: ``unstaged`` → ``git restore --worktree`` (a staged part of the same file survives; a modify-delete is recreated from the index), ``untracked`` → ``git clean -f`` (which can only ever delete untracked, non-ignored files). Clients must confirm before calling it; it is never one tap.

#### Commit context route

``GET …/git/commit/context`` → ``GitCommitContextResponse`` ``{author {name, email} | null, head {oid, short_oid, subject, body} | null}``: ``author`` is what ``git var GIT_AUTHOR_IDENT`` resolves under the same strictness ``git commit`` applies (``null`` means the commit would be refused with ``identity_required``); ``head`` is ``null`` on an unborn branch, so the commit sheet can show who is committing, prefill an Amend, and hide Amend when there is nothing to amend.

#### Commit route

``POST …/git/commit`` with ``GitCommitRequest`` ``{message, amend: false, no_verify: false}`` (``message`` non-blank, ≤ 64 KiB, first line is the subject; ``amend`` and ``no_verify`` are optional and default to ``false``, so a client may omit them) commits **the staged set only** (never ``-a``): the message travels on stdin (``-F -``) and is cleaned with ``--cleanup=whitespace`` so a leading ``#`` survives; ``--amend`` / ``--no-verify`` are passed only when asked.

Answers ``GitCommitResponse`` ``{oid, short_oid, subject}`` of the new ``HEAD``. Repository hooks (``pre-commit``, ``commit-msg``, …) run on the agent machine under the agent's account — the same trust boundary as the PTY — with the runner's scrubbed environment.

#### Mutation locking and pathspecs

Every mutation resolves the repository first, then runs under a per-toplevel ``asyncio.Lock`` (two clients of one session cannot interleave index writes) and, on success, publishes ``git.changed`` ``{"project_name": <session's workspace or "">, "toplevel", "common_dir"}`` so every viewer of that repository — including the caller — refreshes through the etag poll; the reads still take no lock.

Pathspecs travel NUL-separated on stdin (``--pathspec-from-file=- --pathspec-file-nul``): no argv limit on Windows, and for ``stage`` / ``discard`` (``add``, ``restore``) one unmatched path fails the whole call before anything is touched; ``unstage`` (``reset``) and an untracked ``discard`` (``clean``) silently skip a path that no longer matches.

An empty ``paths`` list is refused by the schema (``422``) and again by the service itself (``400 bad_path``, for any caller that bypasses the schema) — an empty pathspec file would mean "everything" to git. Only ``git clean`` lacks the stdin option and takes argv in chunks of 100.

#### Mutation errors

Errors are identical on both transports:

| Status | Cause |
|--------|-------|
| ``404`` session / ``503 git_unavailable`` / ``504 git_timeout`` / ``500 git_error`` | As for the reads. |
| ``400 {"detail": {"code": "bad_path" \| "bad_scope" \| "cwd_missing" \| "empty_message"}}`` | — |
| ``422`` | A malformed body. |
| **new** ``409 {"detail": {"code": <refusal>, "message": <≤ 500 chars of git output>}}`` | Whenever git declines because of the repository's state. Codes below. |

The ``409`` refusal codes:

| Code | Meaning |
|------|---------|
| ``not_a_repo`` | — |
| ``bare_repository`` | — |
| ``unsafe_directory`` | — |
| ``git_too_old`` | Mutations need git ≥ 2.26 for ``--pathspec-from-file`` on ``reset``; the reads keep 2.15. |
| ``pathspec_mismatch`` | ``add`` / ``restore`` found no file for a path — git touched nothing, refresh. |
| ``identity_required`` | — |
| ``unmerged`` | A commit is refused while conflicts are unresolved. |
| ``nothing_to_commit`` | — |
| ``no_head`` | Amend on an unborn branch. |
| ``hook_failed`` | Exit 1 after the pre-checks — ``message`` is the hook's output. |
| ``index_locked`` | ``index.lock`` exists — another git process is running, retry. |

Old agents answer ``404`` for the new routes; clients never show a mutating control without the matching capability key.

#### Mutation capability keys

``GET /api/version`` ``capabilities.git`` becomes ``{"changes": true, "stage": true, "discard": true, "commit": true}`` (both transports). Clients gate row/section/selection Stage–Unstage on ``stage``, Discard on ``discard``, and the Commit sheet plus the terminal menu's *Commit…* entry on ``commit``.

#### Mutation timeouts

Timeouts: stage / unstage / discard 15 s, commit 25 s (hooks run inside it and the relay gives a proxied request 30 s), context 5 s.

#### Mutation golden fixtures

Golden fixtures ``tests/protocol_fixtures/dto/agent/{GitPathsRequest,GitDiscardRequest,GitMutationResponse,GitCommitRequest,GitCommitResponse,GitCommitContextResponse}.json`` pin the six shapes.

### Delta 2026-08-27: in-session git Changes API

Additive delta within proto-v7 (2026-08-27, in-session git Changes API): **two additive read-only REST routes + one additive capability key + two additive event keys, no version bump.** The agent now answers, for the directory a session was spawned in (workspace root or linked worktree — clients never send a path to run in).

#### Status route

``GET /api/sessions/{session_id}/git/status?etag=<opaque>`` → ``GitStatusResponse``. **Every key is always present.**

| Field | Notes |
|-------|-------|
| ``session_id`` | — |
| ``cwd`` | Nullable. |
| ``etag`` | Covers the porcelain output, the resolved repo and the state, so a commit or a finished merge moves it; an untracked file's *content* change does not (porcelain carries no hash for it). |
| ``unchanged`` | ``true`` (the supplied ``etag`` still matches) carries ``repo: null``, ``entries: []``, ``counts: null`` and means "keep your cached body". |
| ``unavailable_reason`` | ``null`` / ``not_a_repo`` / ``bare_repository`` / ``cwd_missing`` / ``unsafe_directory`` / ``git_too_old``. |
| ``repo`` | ``toplevel`` / ``git_dir`` / ``common_dir`` as absolute paths with forward-slash separators (backslash bytes in a POSIX filename are kept verbatim), plus the fields below. |
| ``repo.is_linked_worktree`` | — |
| ``repo.head`` | ``{oid, short_oid, branch, detached, initial}`` with nullable oid/branch. |
| ``repo.upstream`` | ``{ref, ahead, behind} \| null``; ``ahead`` / ``behind`` are ``null`` when the upstream ref is gone. |
| ``repo.state`` | ``clean`` / ``merging`` / ``rebasing`` / ``cherry_picking`` / ``reverting`` / ``bisecting``. |
| ``entries[]`` | Fields: ``group``, ``path``, ``orig_path``, ``code``, ``index_status``, ``worktree_status``, ``rename_score``, ``submodule``. A file that is both staged and modified yields one entry per group, like VS Code. |
| ``entries[].group`` | ``conflicts`` / ``staged`` / ``unstaged`` / ``untracked``. |
| ``entries[].code`` | One letter, or two for conflicts such as ``UU``. |
| ``counts`` | ``{conflicts, staged, unstaged, untracked, total}``; they come from the full parse. |
| ``truncated`` / ``entry_limit`` | ``entry_limit`` is 5 000. |

Repo *conditions* are ``200`` with ``unavailable_reason`` and ``repo: null``, never HTTP errors.

#### Diff route

``GET /api/sessions/{session_id}/git/diff?path=&scope=staged|unstaged|untracked&context=3&orig_path=`` → ``GitDiffResponse``.

| Field | Notes |
|-------|-------|
| ``path``, ``orig_path`` | Repo-relative as returned by ``status``. |
| ``scope`` | — |
| ``kind`` | ``text`` / ``binary`` / ``submodule`` / ``too_large`` / ``missing``. |
| ``change`` | ``modified`` / ``added`` / ``deleted`` / ``renamed`` / ``copied`` / ``type_changed``; ``null`` only for ``missing``. |
| ``old_mode`` / ``new_mode`` | Nullable. |
| ``additions``, ``deletions`` | — |
| ``hunks[]`` | ``{old_start, old_lines, new_start, new_lines, heading, lines[] {t: ctx\|add\|del, old, new, text, no_newline}}``. |
| ``truncated`` | — |
| ``total_lines`` | Body lines seen — a lower bound when the byte cap killed git. |
| ``line_limit`` | 5 000. |
| ``byte_limit`` | 1 MiB. |

* Past the line cap the agent keeps counting but returns no further hunks, so a sparse diff never ships header-only hunks after the preview (clients still skip a header-only hunk of a truncated diff).
* The agent parses the unified diff; ``\r`` is preserved verbatim in ``text``.
* Pass the entry's ``orig_path`` for a rename, because a pathspec-limited ``git diff -M`` cannot see the rename's source otherwise.
* Conflicted files (group ``conflicts``) are requested with ``scope=unstaged`` and are diffed against ``HEAD``. Conflict markers appear as ``+`` lines; a modify/delete conflict whose working-tree file equals ``HEAD`` answers ``kind: text`` with no hunks. ``scope=staged`` on an unmerged path is ``kind: missing``.
* Untracked diffs are synthesised by the agent (no ``/dev/null`` — broken on Git for Windows) and only for paths git itself lists as untracked and not ignored (``ls-files --others --exclude-standard``; ``.git/`` and gitignored files answer ``kind: missing``). A symlink diffs as its target text with mode ``120000``.
* ``context`` is clamped to 0–5 000 (the line cap). At the cap an untruncated diff is the whole file as one hunk, which is how clients request their *Full file* view.

#### Changes API errors

Errors are identical on the direct and relay transports:

| Status | Body and cause |
|--------|----------------|
| ``404`` | ``{"detail": "Session '<id>' not found"}``. |
| ``400`` | ``{"detail": {"code": "bad_scope" \| "bad_path" \| "<unavailable_reason>"}}``. ``path`` must normalise to a repo-relative POSIX path — no absolute, drive-letter, ``..`` or NUL. |
| ``503`` | ``{"detail": {"code": "git_unavailable"}}`` when no ``git`` binary is on the agent's PATH. |
| ``504`` | ``{"detail": {"code": "git_timeout"}}``. |
| ``500`` | ``{"detail": {"code": "git_error", "message": …}}`` for an unexpected git failure. A repository path containing a literal newline is unsupported and always answers this. |

Old agents answer ``404`` for both routes → clients render an "update your agent" state; the capability key lets them gate proactively.

#### Changes capability key

``GET /api/version`` gains ``capabilities.git = {"changes": true}`` (emitted by both transports, next to ``capabilities.cli``).

#### git.changed payload

``git.changed`` (published after a successful branch/worktree delete) gains ``toplevel`` and ``common_dir`` — the workspace's resolved repository root and common git dir, ``null`` when the workspace is no longer a repo — so a session whose ``repo.common_dir`` (linked worktree) or ``repo.toplevel`` matches can invalidate its Changes cache even when it has no ``project_name``.

Payload: ``{"project_name", "toplevel", "common_dir"}``. All three clients read the payload by key and ignore unknown ones.

#### Changes bounds and safety

Every git call goes through a dedicated runner:

* ``timeout`` + ``max_bytes`` enforced by killing the whole process tree (``taskkill /T`` on Windows, where PATH usually resolves to the ``cmd\git.exe`` wrapper).
* A scrubbed environment: every inherited ``GIT_*`` variable removed — repository redirection, config injection, external programs and trace files alike — and ``LC_ALL=C``, ``GIT_TERMINAL_PROMPT=0``, ``GIT_OPTIONAL_LOCKS=0`` set.
* ``--no-optional-locks --literal-pathspecs -c core.quotePath=false``.
* ``--no-ext-diff --no-textconv`` on every diff call (numstat and patch alike) so a repository's ``.gitattributes`` diff drivers can never execute. The patch call alone also sets ``--submodule=short`` so a user's ``diff.submodule`` setting cannot change the parsed format.

Git ≥ 2.15 is required (older → ``git_too_old``). The relay's 4 MB tunnel frame is why the caps are server-side (5 000 entries; 1 MiB / 5 000 lines per diff).

User-side accelerators for very large trees are ``git update-index --untracked-cache`` and ``core.fsmonitor``; the agent never watches files.

#### Changes golden fixtures

Golden fixtures ``tests/protocol_fixtures/dto/agent/{GitStatusResponse,GitDiffResponse}.json`` pin both shapes; each ``decoded_canonical`` equals its ``wire`` with null-valued keys removed (the Swift ``Codable`` nil-dropping rule).

### Delta 2026-08-23: Codex model catalog

Additive delta within proto-v7 (2026-08-23, Codex model catalog): **additive optional key + one relaxed field, no version bump.**

Each ``capabilities.cli.<cli>`` entry on ``GET /api/version`` (see the proto-v5 CLI-availability bullet for the base ``{"available": <bool>}`` shape) may also carry:

| Key | Meaning |
|-----|---------|
| ``models`` | The agent's enumeration of that CLI's launchable models, in CLI-reported order. Re-enumerated when older than 300 s, on the next ``GET /api/version``; a failed refresh keeps the last good list. |
| ``model_details`` | An array of ``{"id": <str>, "efforts": [<str>, …], "default_effort"?: <str>}`` for CLIs whose catalog exposes per-model reasoning levels (today: Codex, via ``codex debug models``). |

* Both keys are omitted — never emitted empty or null — when enumeration is unsupported or produced nothing; clients then fall back to their hardcoded model/effort lists, so old and new agents degrade identically.
* An entry may also carry ``"models_pending": true`` (omitted, never false): the agent's enumeration (at startup, or a refresh after the 300 s expiry) was still running when this response was built and *this CLI's own* enumeration had not yet produced a result.
* The absence of ``models``/``model_details`` in a marked entry is provisional, not authoritative: clients keep persisted catalog selections instead of reconciling them away, and re-probe until an unmarked answer arrives.
* The presence of ``models_pending`` also proves a catalog-era agent (pre-catalog agents never emit it).
* Emitted by the shared ``build_cli_capabilities`` builder on both the direct and relay transports.

#### Free-form reasoning effort

``codex_options.reasoning_effort`` is relaxed from the proto-v5 enum (``minimal`` | ``low`` | ``medium`` | ``high``) to a free-form string on the agent: the effort vocabulary is now enumerated per-model at runtime, and a closed set would reject values the agent itself just advertised (e.g. ``xhigh``/``max``/``ultra`` on the gpt-5.6 catalog).

The value is embedded after ``=`` inside the single exec'd argv element ``-c model_reasoning_effort=<v>``, so no flag-smuggling path opens up.

### Delta 2026-08-11: Claude debug toggle

Additive delta within proto-v7 (2026-08-11, Claude debug toggle): **additive optional field, no version bump.** ``claude_options`` gains ``debug`` — bool, default ``false`` — emitted by the agent as ``--debug``.

It is a per-session choice, surfaced as a **Debug logging** toggle in all three clients' create-session wizards, default off.

The relay forwards ``claude_options`` opaquely, so ``central_server`` is untouched.

#### Debug default and compatibility

The wire-absence default (``false``) **matches** the clients' UI default, which is what makes this additive rather than a ``skip_permissions``-style hazard: an omitted field means exactly what a client leaving the toggle off means. Old client + new agent therefore lands on debug **off** — the intended outcome.

New client + old agent is a harmless no-op: the old agent ignores the unknown key and keeps hardcoding ``--debug`` until it updates.

### Delta 2026-08-05: stale-attach fix

Additive delta within proto-v7 (2026-08-05, stale-attach fix): **agent-side only — no wire change, no version bump.** ``RelayClient._handle_session_input`` no longer auto-creates a session for a ``CH_SESSION_IO`` frame naming an unknown ``session_id``; it drops the frame and answers with the same ``stopped`` state frame ``_handle_mobile_attach`` already sends for a stale attach (both now share ``_send_stopped_frame``).

Auto-create used to fire off the bare resize frame that all three clients send on every socket connect, so merely attaching to a stale id silently spawned a real login shell.

The empty-payload guard now runs first. An unpatched client paired with a fixed agent needs no changes: it receives exactly the ``stopped`` frame the attach path has always sent for a stale id and renders a stopped session instead of a phantom shell — old client + new agent is the supported combination.

Deciding that a session is *gone* (rather than merely stopped) stays a client-side judgement from the ``sessions.changed`` snapshot, not a wire signal.

## proto-v6 (superseded by proto-v7)

* Introduced: 2026-06-26
* App support: ``APP_PROTOCOL_VERSION = 6`` (Android), ``PROTOCOL_VERSION = 6`` (Python — both ``mobaide_agent`` and ``central_server``).

### Claude options redesign (breaking)

Change vs proto-v5: **breaking** to the ``claude_options`` shape (pre-production, no compatibility window). Replaces Claude's boolean ``max_effort`` with a rich option set mirroring the Codex precedent (CLA-84). The version is bumped so the three artifacts stay in lockstep and an old client is cleanly rejected (``4002`` + HTTPS-bootstrap auto-update) rather than silently launching with the wrong reasoning level.

### Claude options wire shape

Wire shape (delta from proto-v5), all on ``CH_CONTROL`` (forwarded verbatim by ``central_server`` — no server logic change).

The ``create_session`` control message (the ``POST /api/sessions`` body proxied over ``CH_CONTROL``, and the Auto Scan ``claude_options``) drops ``max_effort`` (bool) and gains five fields:

| Field | Type | Notes |
|-------|------|-------|
| ``model`` | str\|null | A curated Claude alias (``opus`` \| ``sonnet`` \| ``haiku`` \| ``fable``) or null for the account default. Free-form on the server (the client curates the list); emitted as ``--model <alias>``. |
| ``effort`` | ``low`` \| ``medium`` \| ``high`` \| ``xhigh`` \| ``max`` \| null | Every non-null level is emitted as ``--effort <level>`` (``high`` included); null emits no flag. Also emitted when ``ultracode`` is on: since Claude Code 2.1.284 Ultracode leaves the effort unchanged. |
| ``fast_mode`` | bool | Opus-only fast mode. See the ``--settings`` note below. |
| ``ultracode`` | bool | See the ``--settings`` note below. |
| ``append_system_prompt`` | str\|null | Emitted as ``--append-system-prompt <text>``. |

* ``high`` included: with no flag the CLI falls back to the operator's persisted ``effortLevel`` / per-model default, which is not reliably ``high``.
* ``fast_mode`` and ``ultracode`` are both emitted through a single merged ``--settings`` dict (``{"fastMode": true, "ultracode": true}``), merged into the per-session attention-hooks settings file when one is written — never two separate ``--settings`` flags.

``codex_options`` and all other CH_CONTROL / CH_EVENTS / CH_SESSION_IO shapes are unchanged.

### Managed Gemini CLI (CLA-87)

Managed **Gemini CLI** as a third coding agent (CLA-87 — **additive, no version bump**): Gemini is wired through the same extension points the Codex foundation established, so no JSON shape breaks and the version stays at ``6``.

An old proto-v6 client is unaffected (it never sends ``cli:"gemini"``); a new client feature-detects Gemini via the ``capabilities.cli`` advertisement rather than a version gate — the same forward-compat contract that made the Codex auth/login and CLI-availability additions no-bump changes (see proto-v5).

#### Gemini create_session fields

``create_session`` (``POST /api/sessions`` proxied over ``CH_CONTROL``): ``cli`` gains the value ``"gemini"`` and a new optional ``gemini_options`` object, plus the shared ``worktree`` / ``branch_name`` intent. Exactly one of ``claude_options`` / ``codex_options`` / ``gemini_options`` is honoured per session.

| ``gemini_options`` field | Notes |
|--------------------------|-------|
| ``model`` | Free-form string: a preset alias ``auto`` / ``pro`` / ``flash`` / ``flash-lite``, any concrete model id, or null. |
| ``approval_mode`` | ``default`` \| ``auto_edit`` \| ``yolo`` \| ``plan``; ``--approval-mode`` replaces Gemini's deprecated ``--yolo``. |
| ``include_directories`` | Array of str. |
| ``sandbox`` | bool. |

#### Gemini session kind

``session_to_wire_dict`` ``kind`` gains the value ``"gemini"`` — the Android client already coerces an unknown ``kind`` forward-compatibly (a typed ``Gemini`` enum member lands with the create-session UI, CLA-88).

#### Gemini missing binary and auth

Missing binary → ``gemini_cli_missing: true`` + ``searched_paths`` (``503`` / ``session_create_failed``); an unauthenticated host → ``gemini_auth_required: true`` (``409``, non-``401`` for the same app-JWT-interceptor reason as Codex).

Auth is **detection-only**: Gemini has no ``login`` / ``--with-api-key`` subcommand and its OAuth needs a browser, so there is **no** ``POST /api/gemini/login`` route — the operator authenticates ``gemini`` on the host (``GEMINI_API_KEY`` / ``GOOGLE_API_KEY`` / Vertex-AI credentials / cached OAuth). In-app API-key entry is deferred (CLA-91).

#### Gemini CLI capability

``capabilities.cli`` on ``GET /api/version`` gains a ``gemini`` entry from the same registry-driven builder, so the mode-select screen enables Gemini only when its binary resolves on the host.

### APNs push pipeline (CLA-106)

APNs push pipeline for session attention (CLA-106 — **additive, no version bump**; neither ``envelope.py`` copy changes, so the diff guard is untouched). Fills the iOS-09 gap: a suspended iOS app has no live socket, so the server must be able to *see* attention (today it rides the server-opaque ``CH_EVENTS``) and push it.

#### User-scoped events channel

**User-scoped events channel** (``/relay/ws/user-events``, documented here for the first time): a one-way server→client text channel authenticated with the dashboard/user JWT. Each frame is a JSON envelope ``{"type": <kind>, "payload": {...}}``.

Existing kinds (all server-originated): ``agent.status_changed`` ``{"agent_id", "online", "agent_protocol_version"?, "strict_mode"?}`` (the version and the mode are present on ``online: true`` only — the negotiated protocol of the tunnel that just connected and its [strict mode](#secure-channel-strict-mode); clients patch their cached agent row with them, so a just-paired or just-updated computer does not keep a missing or stale value. The relay also sends this event after each mode change of an online agent) and ``template.created`` / ``template.updated`` (full template row) / ``template.deleted`` ``{"template_id", "version", "updated_at"}``. Clients must ignore unknown kinds (both apps already do — Android ``else -> Unit``, iOS ``default: .none``).

#### Session attention user event

New user-event kind ``session.attention`` — payload ``{"session_id", "reason", "title"?, "project_name"?, "exit_reason"?, "kind"?, "kind_label"?, "agent_id"}`` (slim, not the full session wire dict; ``reason`` is the attention enum; ``kind`` and ``kind_label`` are optional, see Delta 2026-11-10). ``agent_id`` is **stamped by the server** from the authenticated agent tunnel — an agent-supplied value is never trusted.

#### Agent to server user_event message

New agent→server ``CH_CONTROL`` message ``{"type": "user_event", "kind": "session.attention", "payload": {…}}``, sent by the agent alongside (not instead of) the existing opaque ``CH_EVENTS`` ``session.attention`` publication, on attention **set** only.

The server validates the kind against an allowlist (only ``session.attention``; Delta 2026-12-14 adds ``session.attention_cleared``), broadcasts it via the user-events channel, and hands it to the push dispatcher along with the devices that channel already reaches. Back-compat: an old server WARN-counts the unknown control type and drops it; an old agent simply never sends it (no pushes, previous behaviour).

#### Per-device presence gating

**Presence gating is per device, not per account.** A client may pass its registered ``device_id`` as a query param on ``/ws/user-events``; the server accepts it only when it matches one of that user's own non-revoked device rows, and treats it purely as a delivery hint (an absent or unrecognised value is logged and the socket serves events as before — it simply cannot suppress anything).

The dispatcher then pushes to every registered device **except** those holding such a socket, so WebSocket delivery still wins for a connected device while a second, sleeping device is not muted by it.

#### Push dispatch

**Push dispatch** (server→APNs, not a wire-protocol surface but recorded for the delivery contract): alert push (never silent), one per targeted device of the user, ``apns-collapse-id`` = ``thread-id`` = ``session_id`` (matches the clients' notification identifier so replace/suppress/reconcile semantics hold), ``aps.alert`` title/body from the shared attention content map, custom data ``session_id`` + ``agent_id`` for the tap deep link.

Requires ``APNS_KEY_PATH`` / ``APNS_KEY_ID`` / ``APNS_TEAM_ID`` / ``APNS_TOPIC`` on the server; unconfigured → dispatch disabled, WebSocket-only delivery (no errors).

#### Push-token REST

**REST**: ``POST /api/devices/{device_id}/push-token`` ``{"platform": "ios", "token": <hex>, "environment": "sandbox"|"production"}`` → ``204`` (``404`` when the device isn't the caller's or is revoked); ``DELETE`` on the same path clears the stored token (sign-out).

``mobile_devices`` gains nullable ``platform`` / ``push_token`` / ``push_environment`` columns; ``MobileTokenRequest`` and the pairing-claim body gain an optional ``platform`` field (iOS sends ``"ios"``; Android sends nothing — server-side optional). A cross-tenant device reassign, a device revoke, and an APNs ``410 Unregistered``/``BadDeviceToken`` result all clear the stored token.

### Server-synced saved keyboard shortcuts (CLA-137)

Server-synced saved keyboard shortcuts (CLA-137 — **additive, no version bump**; ``central_server`` + clients only, the agent protocol is untouched). Persistent named chord buttons per session kind, shared across the user's devices — the server stores ``kind`` (SessionKind wire name) and ``chord_token`` (the client's ``KeyChord.token()`` string) opaquely and never interprets either.

#### Shortcut user events

New user-event kinds (server-originated, same envelope as ``template.*``): ``shortcut.created`` / ``shortcut.updated`` (full shortcut row: ``{"shortcut_id", "kind", "chord_token", "name"?, "position", "created_at", "updated_at", "version"}``) and ``shortcut.deleted`` ``{"shortcut_id", "version", "updated_at"}``. Clients ignoring unknown kinds (both apps) make this a no-op for older builds.

#### Shortcuts REST

Dashboard/user JWT, non-admin.

| Route | Body | Result and notes |
|-------|------|------------------|
| ``GET /api/shortcuts`` | none | List. |
| ``POST /api/shortcuts`` | ``{"kind", "chord_token", "name"?}`` | ``201`` — an **upsert**: re-saving an existing live (kind, chord_token) updates its name (when provided) instead of duplicating, still ``201``. |
| ``PATCH /api/shortcuts/{id}`` | ``{"name"}`` | Renames. The field is required (an empty body ``{}`` → ``422``, it must not silently clear). |
| ``DELETE`` | none | ``204`` soft-delete. |

* ``""`` (or explicit null) clears the name back to null (the Android JSON encoder omits null defaults, so the empty string is the wire's "clear" sentinel).
* Ownership violations → ``403`` — and since the ownership probe filters soft-deleted rows, a **repeat** ``DELETE`` of an already-deleted shortcut also answers ``403``, not ``204``.
* DELETE is therefore **not idempotent**: a client whose UI lets the same row be removed twice must treat ``403``/``404`` on an id from its own list as "already gone" rather than reporting a failure the user would rightly disbelieve.

## proto-v5 (superseded by proto-v6)

* Introduced: 2026-06-21
* App support: ``APP_PROTOCOL_VERSION = 5`` (Android), ``PROTOCOL_VERSION = 5`` (Python — both ``mobaide_agent`` and ``central_server``).

### Codex CLI foundation (CLA-68)

Change vs proto-v4: **additive** (no frame-layout or existing-shape break). Foundation for managing the **Codex CLI** as a second coding agent alongside Claude (CLA-68).

### Codex wire shape

Wire shape (delta from proto-v4), all on ``CH_CONTROL`` (forwarded verbatim by ``central_server`` — no server logic change).

#### Codex create_session fields

The ``create_session`` control message (and the ``POST /api/sessions`` body proxied over ``CH_CONTROL``) gains three optional fields:

| Field | Notes |
|-------|-------|
| ``cli`` | ``"claude"`` \| ``"codex"``: selects the managed CLI. When omitted, the agent infers it from whichever options block is present, so a legacy ``claude_options``-only payload still launches Claude (forward/backward compatible). |
| ``codex_options`` | Object mirroring ``claude_options`` for Codex (fields below). Exactly one of ``claude_options`` / ``codex_options`` is honoured per session. |

``codex_options`` fields:

| Field | Values |
|-------|--------|
| ``model`` | str\|null |
| ``sandbox`` | ``read-only`` \| ``workspace-write`` \| ``danger-full-access`` |
| ``approval`` | ``on-request`` \| ``never``. Codex 0.149 retired ``untrusted``; the agent still accepts it (also in saved Auto Scan options) and reads it as ``on-request``. |
| ``reasoning_effort`` | ``minimal`` \| ``low`` \| ``medium`` \| ``high`` \| null |
| ``full_auto`` | bool — Codex ``--dangerously-bypass-approvals-and-sandbox`` |
| ``auto_review`` | bool — Codex ``--approve-for-me`` (Delta 2026-11-25); not with ``full_auto`` |
| ``initial_prompt`` | str\|null |

#### Codex session kind

The single-session wire dict (``session_to_wire_dict``) ``kind`` field gains a new value ``"codex"`` (alongside ``claude`` / ``auto_scan`` / ``shell``). The Android app models ``kind`` as a typed ``SessionKind`` enum and now carries a ``Codex`` member (CLA-69), so it decodes a v5 session directly rather than relying on the proto-5 version gate to reject it.

For forward-compatibility it also coerces an unknown future ``kind`` to the enum's default (``coerceInputValues`` on the event-bus JSON decoder) instead of dropping the whole event.

#### Codex missing-binary marker

``session_create_failed`` / proxy ``503`` responses for a missing Codex binary carry ``codex_cli_missing: true`` + ``searched_paths`` — the exact parallel of the existing ``claude_cli_missing`` marker.

#### Codex auth and login (CLA-71)

Codex auth/login (CLA-71 — **additive, no version bump**): when Codex is installed but not signed in, the agent guards the spawn path and returns a ``codex_auth_required: true`` marker on session create — HTTP ``409`` (direct REST: marker inside a dict ``detail``; relay proxy: top-level in the body), and top-level on the ``session_create_failed`` control message.

``409`` (not ``401``) so the Android app-JWT interceptor's refresh-retry-on-401 can't swallow the marker before the client reads it. Parallel to ``codex_cli_missing``.

A new authenticated endpoint ``POST /api/codex/login`` (body ``{"api_key": "<secret>"}``) runs ``codex login --with-api-key`` (key fed on stdin, never argv / never persisted by the agent) and returns ``{"authenticated": true}`` on success, or ``400`` with a sanitized detail on a rejected key (also non-``401`` for the same interceptor reason). The app shows a login prompt on the marker, then retries the create.

#### CLI-availability advertisement

CLI-availability advertisement (**additive, no version bump**): the ``capabilities`` field on ``GET /api/version`` — previously always ``{}`` — now carries ``{"cli": {"<cli>": {"available": <bool>}, …}}`` with one entry per registered managed CLI (e.g. ``claude``, ``codex``).

``available`` reflects whether that CLI's binary resolves on the agent host via the same override → env → PATH → fallbacks resolution a real spawn uses. Emitted identically by the direct FastAPI handler and the relay proxy path (one shared builder).

The Android client parses it tolerantly — an absent / old-agent / malformed value is treated as available (optimistic) — and the create-session ``503`` ``<cli>_cli_missing`` / ``409`` ``<cli>_auth_required`` markers remain the authoritative backstop. Drives the mode-select screen's per-CLI button enablement.

(Later extended — see the proto-v7 additive delta of 2026-08-23 for the ``models`` / ``model_details`` keys an entry may also carry.)

### proto-v5 out of scope

Out of scope (downstream issues): Android create-session UI for Codex (CLA-69, done), terminal control-key / approval affordances (CLA-70, done). The agent defaults Codex sessions to a non-interactive sandboxed preset (``--sandbox workspace-write --ask-for-approval never``) and cannot yet mediate in-session Codex approval prompts.

Further Codex-auth work is tracked downstream: device-code login (CLA-79), mid-session re-auth (CLA-80), credential-validity probing (CLA-81).

## proto-v4 (superseded by proto-v5)

* Introduced: 2026-06-09
* App support: ``APP_PROTOCOL_VERSION = 4`` (Android), ``PROTOCOL_VERSION = 4`` (Python — both ``mobaide_agent`` and ``central_server``).

### Session-attention notifications (CLA-64)

Change vs proto-v3: **additive** (no frame-layout or existing-shape break). Adds hook-driven session-attention notifications (CLA-64).

### Attention wire shape

Wire shape (delta from proto-v3), all on ``CH_EVENTS`` (forwarded verbatim by ``central_server``).

#### Session attention event

New event type ``session.attention`` — payload ``{"session": <session dict>}``. Emitted when a Claude Code hook reports the session needs the user. Chat sessions and hookless terminal sessions raise it too (Delta 2026-11-10). The ``attention`` field is one of:

| Value | Meaning |
|-------|---------|
| ``awaiting_permission`` | Permission prompt. |
| ``awaiting_os_permission`` | The agent's macOS startup-stall watchdog: a spawned child producing no output is most likely blocked on an invisible host-desktop TCC file-access modal — additive within proto-v4, no version bump. |
| ``turn_finished`` | Your move — see the attention-gate delta below. |
| ``ended`` | SessionEnd. |
| ``turn_failed`` | The turn ended in an error (added 2026-11-10). |

It is a one-shot notification trigger; clients that miss it (the in-process ``EventBus`` drops on a full queue) still recover from the snapshot field below. Older clients ignore the unknown type (forward-compatible).

#### Session wire dict attention fields

The single-session wire dict (``session_to_wire_dict`` — used by ``sessions.changed``, ``session.updated``, the ``/ws/sessions`` snapshot and the ``/sessions`` REST list) gains two nullable fields: ``attention`` (``awaiting_permission`` | ``awaiting_os_permission`` | ``turn_finished`` | ``turn_failed`` | ``ended`` | ``null``) and ``exit_reason`` (human-readable end cause from the Claude Code ``SessionEnd`` ``reason``, or ``process_exited`` on an unexpected death).

These let a reconnecting/foregrounding client resync the "awaiting you" state after a missed one-shot event.

#### Hook detection source

Detection source: the agent spawns interactive Claude sessions with a per-session ``--settings`` file wiring ``http`` hooks to a local ``POST /internal/hook`` endpoint (loopback + per-agent token guarded); the old terminal-buffer ``PromptDetector`` heuristic is retired.

### Delta 2026-08-03: attention gate

Additive delta within proto-v4 (2026-08-03, attention gate): **agent-side only — no wire change, no version bump.** The reason enum, the ``session.attention`` event and both snapshot fields are untouched; what changes is *when* the agent raises ``turn_finished``.

#### Stop debounce and dedupe

Claude Code's ``Stop`` fires once per model turn, including every re-invocation a completing background task or subagent causes, so mapping it straight to ``turn_finished`` alerted N+1 times for a session that fanned out N background agents.

It is now debounced and deduped by ``mobaide/core/attention_gate.py`` before it reaches ``TerminalSession.set_attention``: a ``Stop`` whose payload reports ``stop_hook_active``, in-flight ``background_tasks``, or pending ``session_crons`` is dropped, and ``prompt_id`` dedupes repeat stops within one turn.

A suppressed hook never writes the public ``attention`` field, so a client resyncing from a snapshot cannot resurrect a withheld alert.

#### Hook settings registration

The per-session settings file now registers ``Notification`` (``permission_prompt`` **and** ``idle_prompt``), ``Stop``, ``UserPromptSubmit``, ``SessionEnd`` and ``PreToolUse`` (matcher ``*``, ``hook=tool``, 2 s timeout, a per-tool activity heartbeat), and bakes a ``hook=<kind>`` query param into each URL alongside ``session_id``/``token`` so the endpoint classifies without parsing the body. ``idle_prompt`` is the backstop that still alerts when the payload-driven suppression was wrong.

``UserPromptSubmit`` is the turn boundary: it resets the gate and clears the public ``attention`` field, so a turn answered on the host cannot leave a stale badge that mutes later turns.

#### set_attention equality guard

``set_attention`` gained an equality guard: re-raising the reason already pending refreshes state without re-emitting the one-shot event. A changed ``exit_reason`` still emits, so the second ``ended`` that a ``/clear`` produces (``SessionEnd`` reason ``clear``, PTY still running) still reaches clients.

#### Hook event registration constraint

**Registration constraint** (``hook_settings.REGISTERED_HOOK_EVENTS``): Claude Code strips an unrecognised ``hooks.<Event>`` key with a validation *warning* and raises a blocking invalid-settings dialog for any validation record when interactive, so registering an event newer than the oldest supported CLI would hang every session at a modal. Matcher values and optional payload fields are safe; new event keys are not.

### Delta 2026-06-12: Send-button submit fix

Additive delta within proto-v4 (2026-06-12, Send-button submit fix): the PTY frame set on ``/ws/session/<id>`` and the ``CH_SESSION_IO`` channel gains one C->S type and one semantic change. No version bump: the frame *layout* (1 type byte + payload) is unchanged, the new type is purely additive, ``central_server`` forwards ``CH_SESSION_IO`` payloads opaquely, and the app + agent ship together pre-production.

#### Submit frame 0x6d

New C->S frame ``0x6d`` / ``'m'`` (**submit**): the agent writes the payload to the PTY, pauses ``SUBMIT_CR_DELAY_SECONDS`` (0.2 s), then writes CR as a **separate** PTY write. Ink TUIs (Claude CLI) treat a CR embedded in the same stdin chunk as pasted content; only a CR arriving as its own later read registers as the Enter key. Frames with an empty payload are dropped — a bare Enter could submit stale composer text.

#### Execute frame 0x78 semantics

Changed ``0x78`` / ``'x'`` (**execute**) semantics: the agent now ends the sequence with the same delayed CR (Ctrl+C → 0.1 s pause → payload → 0.2 s pause → CR). Clients no longer append a trailing ``\r`` to submit or execute payloads; an old client that still sends ``text\r`` gets a harmless extra Enter on an empty composer.

## proto-v3 (superseded by proto-v4)

* Introduced: 2026-05-23
* App support: ``APP_PROTOCOL_VERSION = 3`` (Android), ``PROTOCOL_VERSION = 3`` (Python — both ``mobaide_agent`` and ``central_server``).

### Chunked replay handshake

Breaking change vs proto-v2: the reconnect replay handshake is now **chunked** and explicitly terminated. Before v3 the handshake was ``state → 'b' → 'o'(entire-ring)`` and the client treated the first ``'o'`` after the ``'b'`` marker as both the only replay frame and the trigger to flip back to *Live*.

That made it impossible to replay more than one frame worth of history without the client dropping the *ReplayingBuffer* overlay prematurely, which kept the server ring buffer tiny (``256 KB``). proto-v3 introduces a new frame type ``FRAME_REPLAY_END`` (byte ``0x65`` / ``'e'``) and changes the handshake to ``state → 'b' → 'o'(chunk_0) → 'o'(chunk_1) → … → 'e'``.

The server ring buffer default is also bumped to ``4 MB`` (configurable per session via ``SessionConfig.ring_buffer_bytes``); chunk size is ``64 KB``.

### Replay and incompatible wire shape

Wire shape (delta from proto-v2).

#### Reconnect handshake frames

Reconnect handshake on ``/ws/session/<id>`` and on the ``CH_SESSION_IO`` envelope channel through ``central_server``: ``state-frame → FRAME_REPLAY → N × FRAME_OUTPUT(chunk) → FRAME_REPLAY_END → (live frames…)``. ``N >= 1`` always; an empty ring still emits one empty ``FRAME_OUTPUT`` between the markers so clients can rely on at least one output frame inside the replay span.

Through ``central_server`` (the ``CH_SESSION_IO`` channel and secure session I/O), the live frames after ``FRAME_REPLAY_END`` start with the first output that the replay does not hold: output that the replay holds is not sent again.

#### ReplayingBuffer state

Mobile clients now hold *ReplayingBuffer* state until ``'e'`` is received; chunked ``'o'`` frames in between are appended without state transitions.

#### Incompatible frame manifest_url

``incompatible`` rejection frame (server → agent, text, immediately before the ``4002`` close) now carries an additional ``manifest_url`` field: ``{type:"incompatible", reason, min_client_version, server_protocol_versions, manifest_url}``. The value is a relative path (``/api/v1/agent/manifest.json``) the agent resolves against the relay's HTTPS origin.

The agent's HTTPS-bootstrap path uses it to fetch the signed manifest out-of-band, breaking the chicken-and-egg in which the rejected protocol version is also the channel that would deliver the manifest pointer the agent needs to update past it. The signature remains the trust anchor — a misleading ``manifest_url`` can at worst force a fail-closed ``signature_failed`` outcome.

### HTTPS-bootstrap auto-update path (proto-v3+)

In addition to the in-band manifest delivery (``auth_ok`` and ``agent_manifest_update`` control frames), the agent reaches the same signed manifest over plain HTTPS at ``GET /api/v1/agent/manifest.json`` on the central server. The bootstrap fetch is wired on three triggers:

* **Startup pre-flight** — the lifespan calls ``run_https_update_check`` before the first relay connect, so an outdated agent self-heals during cold boot.

* **Protocol-incompatible recovery** — on close-code ``4002`` the relay's connect loop fires a callback that runs ``run_https_update_check(force=True)`` against the ``manifest_url`` hint from the rejection payload (falling back to the URL derived from ``RELAY_SERVER_URL``).

* **Periodic poll** — a 60-minute background task reconciles any manifest the relay channel missed (queue saturation, missed rebroadcast, etc.).

The HTTPS bootstrap is the floor below the relay-driven path. As long as a deployed agent has shipped with the bootstrap and a pinned trust key (``<prefix>/trust/central_server.pub``), any future ``PROTOCOL_VERSION`` bump is recoverable without operator intervention.

## proto-v2 (superseded by proto-v3)

* Introduced: 2026-05-13; retired: 2026-05-23.
* App support: ``APP_PROTOCOL_VERSION = 2`` (Android), ``PROTOCOL_VERSION = 2`` (Python — both ``mobaide_agent`` and ``central_server``).

### Inline manifest delivery

Breaking change vs proto-v1: the signed manifest **body** is now delivered inline over the relay WebSocket (in ``auth_ok`` and ``agent_manifest_update`` control frames).

The previous design carried only a relative URL pointer (``/api/v1/agent/manifest.json``) and required the agent to fetch the manifest over HTTP — but the agent treated any ``/``-prefixed value as a local filesystem path, so the user-facing "Install now" path always failed with ``signature_failed``. proto-v2 hands the body directly to ``verify_signature``.

### proto-v2 wire shape

Wire shape.

#### Auth handshake messages

Auth handshake (agent ↔ central_server, text frame).

* Agent sends ``{type:"auth", agent_id, token, protocol_version, agent_version, capabilities}``.

* Server replies ``{type:"auth_ok", server_protocol_versions, min_client_protocol_version, server_version, capabilities, latest_agent_version, manifest_body, manifest_signature}`` OR closes with code ``4002`` and emits ``{type:"incompatible", reason, min_client_version, server_protocol_versions}``.

  ``manifest_body`` is the full signed JSON body (``version``, ``tarball_url``, ``tarball_sha256``, ``wheel_url``, ``wheel_sha256``, ``released_at``, …), exactly the bytes the release pipeline Ed25519-signed.

#### Manifest push message

Push (server → agent, CH_CONTROL): same shape as ``auth_ok`` for the manifest fields — ``{type:"agent_manifest_update", version, manifest_body, manifest_signature}``.

#### Mobile to agent server_info

Mobile ↔ agent (text frame, after auth + before binary handshake): ``{type:"server_info", agent_version, protocol_version, supported_protocol_versions, capabilities}``.

#### Version REST route

REST: ``GET /api/version`` returns ``{name, server_version, protocol_versions, min_client_version, capabilities, latest_agent_version}``. ``latest_agent_version`` is the published version only when it is higher than ``server_version``, else ``null``: the updater installs only a higher version, so a lower one is not offered. The manifest body / signature is intentionally NOT exposed here — agents receive it on the relay tunnel; install scripts fetch ``GET /api/v1/agent/manifest.json`` directly during bootstrap.

## Application-level WebSocket close codes

The following codes are used in the application-private range (4000–4999). They are version-independent (not tied to any ``protocol_version`` integer) and apply to every current proto-v revision.

| Code | Constant | Direction | Semantics |
|------|----------|-----------|-----------|
| 4001 | ``AUTH_FAILED_CLOSE_CODE`` | server → client | JWT missing, expired, or invalid, **or** a device-bound JWT (a mobile token, or a user JWT carrying a ``device_id`` claim) issued at or before its device's revoke. Details below. |
| 4002 | ``PROTOCOL_INCOMPATIBLE_CLOSE_CODE`` | server → agent | Agent's ``protocol_version`` is not in the server's ``SUPPORTED_PROTOCOL_VERSIONS``. Details below. |
| 4010 | ``WS_CLOSE_ADMIN_REVOKED`` | server → client/agent | Admin permanently deleted the user or unregistered the agent, **or** the user self-scheduled deletion via ``POST /api/auth/me/delete`` (CLA-61) and the server is tearing the live session down before committing the schedule. Details below. |
| 4011 | ``WS_CLOSE_ADMIN_FORCE_DISCONNECT`` | server → client/agent | Admin issued a non-destructive force-disconnect. Credentials remain valid; the client/agent **may** reconnect. Deliberately distinct from 4001 so Android does not treat this as an auth failure. |
| 4012 | ``WS_CLOSE_AGENT_TRANSIENT_OFFLINE`` | server → mobile client/agent | The mobile client tried to attach to a per-agent relay endpoint while the agent's tunnel was not currently connected (transient: agent restart, crash, network blip, deploy). Details below. |
| 4013 | ``WS_CLOSE_STREAM_DESYNC`` | server → mobile client | The relay could not queue a ``session_io`` frame for this client (its send queue was full), so the ordered byte stream has a hole. Reconnect to get a clean replay. Details below. |

The codes ``4020`` to ``4028`` belong to the proto-v8 secure channel. See [Secure channel close codes](#secure-channel-close-codes).

### Close code 4001 details

* ``DELETE /api/devices/{device_id}`` also closes that device's live sockets (per-agent mobile sockets and ``/ws/user-events`` sockets bound by claim or verified hint) with this code and the reason frame ``device_revoked``.
* Deliberately not 4010, which clients render as "account removed".
* Android treats this as a session-expiry trigger (force logout).

### Close code 4002 details

* The relay never authenticates — but the agent's HTTPS-bootstrap path (see "HTTPS-bootstrap auto-update path" in the proto-v3 section) fetches the signed manifest from ``/api/v1/agent/manifest.json``, stages the new release, and the supervisor respawns the agent on the upgraded binary.
* The relay's reconnect-backoff jumps to ``reconnect_max_delay`` on this code so the per-60s log churn stops while the binary swap is in flight.

### Close code 4010 details

* **Also** emitted by the auth dependencies (`ws_authenticate_user`, `ws_authenticate_mobile`) when a still-cryptographically-valid JWT references a user/agent that has been cascade-deleted — so the offline-then-reconnect logout path renders the same "account removed" message as the synchronous teardown.
* The CLA-61 sweeper also fires this code at final-purge time so any reconnected client on a stale token is forced out.
* All associated sessions are terminated and credentials are invalid.
* Android displays a user-visible "account removed" snackbar and permanently suppresses auto-reconnect.

### Close code 4012 details

* Also emitted to paired mobile clients when an agent's tunnel disconnects mid-session.
* Sent to the agent's tunnel, with the reason ``credentials_rotated``, when its owner rotates its token: a re-pair, or ``POST /api/agents/{agent_id}/reregister``. The old token stops working at once; the agent's next connect with it gets ``4001``. The paired mobile clients get ``4012`` as for any tunnel loss.
* The mobile client's credentials remain valid; it **must** continue its exponential-backoff reconnect loop.
* Deliberately distinct from 4010 so Android does not treat a transient agent restart as a destructive admin-revoke.

### Close code 4013 details

* Sent only on ``/relay/ws/session/{agent_id}/{session_id}``. A ``session_io`` stream has no sequence numbers and no resync frame, so one lost ``o`` frame leaves the terminal drawn at the wrong place until the socket reconnects.
* When the relay's per-client send queue (5,000 frames) is full, it unregisters the client at once, empties its queue, and closes with this code. No frame from after the first drop reaches the socket. The close waits at most 5 s; a peer that still does not read usually sees 1006 instead.
* The client **must** reconnect as for any recoverable close. The attach replays the ring (``s → b → o… → e``), and ``b`` clears the screen. Android, iOS and web already reconnect on unknown codes.
* The JSON channels (``sessions_list``, ``events``, ``autoscan``) keep the drop policy: they reseed from a snapshot or a resume cursor on connect.
* Each close counts once as ``stream_desync_close`` in ``monitoring.sample`` ``queue_drops`` and logs one ``relay.stream_desync`` WARN line.

## proto-v1 (superseded by proto-v2)

* Introduced: 2026-04-26; retired: 2026-05-13.

* Carried ``manifest_url`` + ``manifest_signature`` in ``auth_ok`` and ``agent_manifest_update``. The agent treated the relative URL as a local file path, producing a fail-closed ``signature_failed`` on "Install now". See proto-v2 above for the fix and the new shape.

## How to bump

1. Increment ``PROTOCOL_VERSION`` and update ``SUPPORTED_PROTOCOL_VERSIONS`` in **both** ``mobaide_agent/mobaide/relay/envelope.py`` and ``central_server/central_server/relay/envelope.py``. The CI ``protocol-integrity`` workflow rejects any commit that drifts the two.

2. Update the ``BuildConfig.APP_PROTOCOL_VERSION`` field in ``android/app/build.gradle.kts`` to match, the ``APP_PROTOCOL_VERSION`` / ``MIN_SERVER_PROTOCOL_VERSION`` values in ``ios/Config/Protocol.xcconfig``, and ``APP_PROTOCOL_VERSION`` in ``web/src/api/bootstrap.ts``.

   The ``protocol-integrity`` workflow asserts all three ``APP_PROTOCOL_VERSION`` values are equal (and iOS's ``MIN_SERVER_PROTOCOL_VERSION`` equals Android's — the web gate is set membership against the server's advertised list and carries no floor of its own), so a bump that misses a client fails CI.

3. Update ``tests/protocol_golden.json`` to match the new shape; any change must update the golden file or CI fails.

4. Add a new section to this file documenting the change.

5. Tag the protocol commit ``proto-v<N>``.

### HTTPS-bootstrap pre-requisite

Before bumping ``PROTOCOL_VERSION``, confirm that **every deployed agent release in the support window already speaks the HTTPS-bootstrap path** (this means every release at or after ``agent-v0.2.5``).

The bootstrap is the only channel that can deliver a manifest pointer to an agent whose ``protocol_version`` is below ``MIN_CLIENT_PROTOCOL_VERSION``; an agent that pre-dates the bootstrap is stranded by any incompatible bump and must be reinstalled by hand.

The release pipeline does not enforce this gate yet — it is a release-checklist item until the ``test_e2e_autoupdate`` suite grows coverage for the bootstrap path itself.
