# central_server Changelog

## [0.2.52](https://github.com/syrax90/mobaide/compare/server-v0.2.51...server-v0.2.52) (2027-01-02)


### Features

* **agent,server,android,ios,web:** accept only enrolled devices over the secure channel by default ([#1242](https://github.com/syrax90/mobaide/issues/1242)) ([#1255](https://github.com/syrax90/mobaide/issues/1255)) ([fb0ea57](https://github.com/syrax90/mobaide/commit/fb0ea574a52fbd37cdbeca5bcb19d0db7630b964))
* **server:** replace the hero screenshot of the rich answers page with demo clips ([#1332](https://github.com/syrax90/mobaide/issues/1332)) ([ce433a6](https://github.com/syrax90/mobaide/commit/ce433a64c3df4e90b35e1deb4493f9a97a1a0481))


### Bug Fixes

* **android,ios,web:** keep the encryption keys of an account over a sign-out ([#1312](https://github.com/syrax90/mobaide/issues/1312)) ([38e4d96](https://github.com/syrax90/mobaide/commit/38e4d969e9b583a5b2b44abd78b81eab31701ea2))
* **android:** say that the user must cancel a scheduled account deletion ([#1304](https://github.com/syrax90/mobaide/issues/1304)) ([768be64](https://github.com/syrax90/mobaide/commit/768be6451e500f16f8dee9b6460c581b48179de3))
* **server:** ignore letter case in sign-in emails, keep a reset code after a repeated password, and update a device's last-seen time ([#1302](https://github.com/syrax90/mobaide/issues/1302)) ([1b14425](https://github.com/syrax90/mobaide/commit/1b1442555e3f7cdb73a837e8c10a700bb3013a8b))

## [0.2.51](https://github.com/syrax90/mobaide/compare/server-v0.2.50...server-v0.2.51) (2026-12-31)


### Features

* **agent,android,ios,web:** add a Copilot Fusion tier choice to GitHub Copilot sessions ([#1202](https://github.com/syrax90/mobaide/issues/1202)) ([#1263](https://github.com/syrax90/mobaide/issues/1263)) ([9caa3df](https://github.com/syrax90/mobaide/commit/9caa3df726c9ee795bcd40753e9cd46cb74440d7))
* **agent,server,android,ios,web:** add rich-answer cards to Claude and Codex chat answers ([#1150](https://github.com/syrax90/mobaide/issues/1150)) ([#1272](https://github.com/syrax90/mobaide/issues/1272)) ([111d3c8](https://github.com/syrax90/mobaide/commit/111d3c87890cf5d3cfd200e5ac4b7ab698cdd004))
* **agent,server,web:** add GitHub Copilot and Radius sign-in to Pi chats ([#1262](https://github.com/syrax90/mobaide/issues/1262)) ([9f52246](https://github.com/syrax90/mobaide/commit/9f52246909e04048aa7028015130366ac61b167c))
* **server:** add the rich answers page to the website ([#1310](https://github.com/syrax90/mobaide/issues/1310)) ([4db168e](https://github.com/syrax90/mobaide/commit/4db168e335bfdc963860a83047b10a004017bc16))

## [0.2.50](https://github.com/syrax90/mobaide/compare/server-v0.2.49...server-v0.2.50) (2026-12-24)


### Features

* **server:** add the localhost preview page to the website ([#1260](https://github.com/syrax90/mobaide/issues/1260)) ([f44b82e](https://github.com/syrax90/mobaide/commit/f44b82ec947a883d091939e91c425cbd32564eff))

## [0.2.49](https://github.com/syrax90/mobaide/compare/server-v0.2.48...server-v0.2.49) (2026-12-24)


### Features

* **agent,server,android,ios,web:** allow dev-server previews on a strict computer with the user's consent ([#1252](https://github.com/syrax90/mobaide/issues/1252)) ([#1256](https://github.com/syrax90/mobaide/issues/1256)) ([ac435be](https://github.com/syrax90/mobaide/commit/ac435beb759badfd07a038545e676f979de737ca))
* **agent,server,android,ios,web:** preview the computer's dev server through the relay ([#1041](https://github.com/syrax90/mobaide/issues/1041)) ([#1149](https://github.com/syrax90/mobaide/issues/1149)) ([c4f0f7e](https://github.com/syrax90/mobaide/commit/c4f0f7e9601dbf04b8a4a7e00ffccc61fc9eff03))

## [0.2.48](https://github.com/syrax90/mobaide/compare/server-v0.2.47...server-v0.2.48) (2026-12-23)


### Features

* **server:** update the website for current features ([#1238](https://github.com/syrax90/mobaide/issues/1238)) ([6ac8186](https://github.com/syrax90/mobaide/commit/6ac8186ff98c3b835699ad82be161d7c856c47e5))

## [0.2.47](https://github.com/syrax90/mobaide/compare/server-v0.2.46...server-v0.2.47) (2026-12-22)


### Features

* **agent,server,android,ios,web:** run Claude Code Mode in chat sessions ([#1192](https://github.com/syrax90/mobaide/issues/1192)) ([4908b58](https://github.com/syrax90/mobaide/commit/4908b58ba5d4f48334c37a04e78287b44a6cf8be))


### Bug Fixes

* **agent:** stop asking before read-only shell commands in Copilot chats ([#1221](https://github.com/syrax90/mobaide/issues/1221)) ([43f663d](https://github.com/syrax90/mobaide/commit/43f663dcf48b702422ee99407363278956ab3c76))
* **server:** drop the old tunnel on re-register and fail its proxied requests at once ([#1183](https://github.com/syrax90/mobaide/issues/1183)) ([d7f5049](https://github.com/syrax90/mobaide/commit/d7f5049791ee6f094256c1a4aa30359fcd516ae1))

## [0.2.46](https://github.com/syrax90/mobaide/compare/server-v0.2.45...server-v0.2.46) (2026-12-19)


### Features

* **agent,server,android,ios,web:** run OpenCode voice cleanup on the default provider's small model ([#1142](https://github.com/syrax90/mobaide/issues/1142)) ([8f2f28d](https://github.com/syrax90/mobaide/commit/8f2f28dc46aab5758469ef3d37fe8878e8377155))
* **server,android,ios,web:** warn about Antigravity terms in the voice-cleanup notice ([#1140](https://github.com/syrax90/mobaide/issues/1140)) ([76a240e](https://github.com/syrax90/mobaide/commit/76a240ec1875a3466c55a55b26763ba86bf425c2))


### Bug Fixes

* **ios:** stop a late connection state from unsyncing the sessions list, and fix flaky CI tests ([#1180](https://github.com/syrax90/mobaide/issues/1180)) ([9a7606b](https://github.com/syrax90/mobaide/commit/9a7606b8021d387addd7027731cc7fb0907fd58d))
* **server:** bound relay socket closes and clean up a tunnel whose handshake fails ([#1163](https://github.com/syrax90/mobaide/issues/1163)) ([25a16c8](https://github.com/syrax90/mobaide/commit/25a16c892cdab0336b33cfc643794c32ff01be7c))
* **server:** stop losing pairing claims and racing refreshes from spending credentials ([#1161](https://github.com/syrax90/mobaide/issues/1161)) ([e538738](https://github.com/syrax90/mobaide/commit/e538738554165dbd4bd830ba71106613bdd187a7))

## [0.2.45](https://github.com/syrax90/mobaide/compare/server-v0.2.44...server-v0.2.45) (2026-12-14)


### Features

* **agent,server,android,ios,web:** dismiss another computer's alert when its attention clears ([#1092](https://github.com/syrax90/mobaide/issues/1092)) ([#1133](https://github.com/syrax90/mobaide/issues/1133)) ([947cc19](https://github.com/syrax90/mobaide/commit/947cc19d89d22a1f6be42c2adf7c7e32b3678d3d))
* **agent,server,android,ios,web:** secure channel device approval, approval tickets and strict mode (E2E Stages 3-4) ([#1136](https://github.com/syrax90/mobaide/issues/1136)) ([2cf618f](https://github.com/syrax90/mobaide/commit/2cf618f8d311d31078f6812e1eb35085a450bfa4))

## [0.2.44](https://github.com/syrax90/mobaide/compare/server-v0.2.43...server-v0.2.44) (2026-12-14)


### Features

* **server,web,android,ios:** fold idle workspaces and drag-reorder the sessions tree ([#1128](https://github.com/syrax90/mobaide/issues/1128)) ([ba8ecef](https://github.com/syrax90/mobaide/commit/ba8ecef7a7b965786bc16a6bb17a3bdbe9c325f4))


### Bug Fixes

* **agent:** detect a silent relay tunnel and reconnect ([#857](https://github.com/syrax90/mobaide/issues/857)) ([#1111](https://github.com/syrax90/mobaide/issues/1111)) ([d4913eb](https://github.com/syrax90/mobaide/commit/d4913eb09223b3c0c462feda33d969c6cf2e8710))

## [0.2.43](https://github.com/syrax90/mobaide/compare/server-v0.2.42...server-v0.2.43) (2026-12-11)


### Features

* **android:** notify for attention on every paired computer ([#1090](https://github.com/syrax90/mobaide/issues/1090)) ([#1096](https://github.com/syrax90/mobaide/issues/1096)) ([40ba9e3](https://github.com/syrax90/mobaide/commit/40ba9e305ba909d4693ec45a9b2b2c3866c3d1d2))


### Bug Fixes

* **agent,server,android,ios,web:** pick a listed Gemini Low model for Antigravity voice cleanup ([#1074](https://github.com/syrax90/mobaide/issues/1074)) ([#1081](https://github.com/syrax90/mobaide/issues/1081)) ([8426b1d](https://github.com/syrax90/mobaide/commit/8426b1d9f9db3462942c405f3ed3f69424550840))

## [0.2.42](https://github.com/syrax90/mobaide/compare/server-v0.2.41...server-v0.2.42) (2026-12-06)


### Bug Fixes

* **server:** read from relay event sockets so a client close frees them ([#1025](https://github.com/syrax90/mobaide/issues/1025)) ([#1053](https://github.com/syrax90/mobaide/issues/1053)) ([1dbb338](https://github.com/syrax90/mobaide/commit/1dbb3384e5c9ec3fef76d8c14f127c9f3265ccfd))

## [0.2.41](https://github.com/syrax90/mobaide/compare/server-v0.2.40...server-v0.2.41) (2026-12-05)


### Features

* **android:** say when a chat fork finishes after leaving the chat ([#1037](https://github.com/syrax90/mobaide/issues/1037)) ([fe21074](https://github.com/syrax90/mobaide/commit/fe21074ee8bc93333e9dc89a9b0dd87df65010a4))


### Bug Fixes

* **server,android,ios,web:** show the encryption state right after pairing ([#1059](https://github.com/syrax90/mobaide/issues/1059)) ([a2b9173](https://github.com/syrax90/mobaide/commit/a2b91738d68dc592e43d3c31edca54b1826f9983))

## [0.2.40](https://github.com/syrax90/mobaide/compare/server-v0.2.39...server-v0.2.40) (2026-12-04)


### Features

* **agent,server,android,ios,web:** add the secure channel and turn it on in compatible mode (proto-v8) ([#1046](https://github.com/syrax90/mobaide/issues/1046)) ([c18e263](https://github.com/syrax90/mobaide/commit/c18e26331677828b57538a8e43524fdbfad950b2))

## [0.2.39](https://github.com/syrax90/mobaide/compare/server-v0.2.38...server-v0.2.39) (2026-11-30)


### Features

* **android,ios:** open agent settings from each agent's menu in My Agents ([#1019](https://github.com/syrax90/mobaide/issues/1019)) ([77fa383](https://github.com/syrax90/mobaide/commit/77fa38384b69c05723b41a6f3e49f18a212b983e))


### Bug Fixes

* **server,web:** close a session socket whose send stalls ([#1022](https://github.com/syrax90/mobaide/issues/1022)) ([7733c7b](https://github.com/syrax90/mobaide/commit/7733c7b51b573357df21cddaeb922d1a347ee80b))
* **server:** unregister a dead user-events websocket from the relay ([#1024](https://github.com/syrax90/mobaide/issues/1024)) ([fffba44](https://github.com/syrax90/mobaide/commit/fffba44d3995cce64bb72e96253aea362ad3b222))

## [0.2.38](https://github.com/syrax90/mobaide/compare/server-v0.2.37...server-v0.2.38) (2026-11-30)


### Features

* **agent,server:** sign pairings with the relay key only and pin the installer's signature check ([#1014](https://github.com/syrax90/mobaide/issues/1014)) ([31dfdad](https://github.com/syrax90/mobaide/commit/31dfdad23b8ab5c7a7c41d1b4148ea51dd5bd78f))

## [0.2.37](https://github.com/syrax90/mobaide/compare/server-v0.2.36...server-v0.2.37) (2026-11-29)


### Features

* **server:** add an Auto Scan page for GitHub issues ([#1010](https://github.com/syrax90/mobaide/issues/1010)) ([ef5bda2](https://github.com/syrax90/mobaide/commit/ef5bda2227a7e2d5470d84720126509467b86133))

## [0.2.36](https://github.com/syrax90/mobaide/compare/server-v0.2.35...server-v0.2.36) (2026-11-28)


### Features

* **agent,server,android,ios,web:** answer chat permission requests from the notification ([#1000](https://github.com/syrax90/mobaide/issues/1000)) ([c4ac9ee](https://github.com/syrax90/mobaide/commit/c4ac9eee8c7f4e81a9db2d16ffb937e44c01f842))

## [0.2.35](https://github.com/syrax90/mobaide/compare/server-v0.2.34...server-v0.2.35) (2026-11-27)


### Features

* **agent,server,android,ios:** harden the agent update trust chain ([#996](https://github.com/syrax90/mobaide/issues/996)) ([07ffd63](https://github.com/syrax90/mobaide/commit/07ffd633bb54b79a1db62f90683eb662d245d7f0))

## [0.2.34](https://github.com/syrax90/mobaide/compare/server-v0.2.33...server-v0.2.34) (2026-11-27)


### Documentation

* **server:** let the privacy policy cover service emails ([#988](https://github.com/syrax90/mobaide/issues/988)) ([766e3cd](https://github.com/syrax90/mobaide/commit/766e3cd377ff49ad359a48a8aba15b1b1f1a277d))

## [0.2.33](https://github.com/syrax90/mobaide/compare/server-v0.2.32...server-v0.2.33) (2026-11-25)


### Features

* **server:** add a page per AI agent with web, Android and iPhone demos ([#977](https://github.com/syrax90/mobaide/issues/977)) ([3fc056d](https://github.com/syrax90/mobaide/commit/3fc056d916f24a43ca372c8aeb0b6f5d59c09182))
* **server:** mention Keep awake on the landing page ([#980](https://github.com/syrax90/mobaide/issues/980)) ([5c32e47](https://github.com/syrax90/mobaide/commit/5c32e4712fa94098f9ac0efa8e761a6678257aed))

## [0.2.32](https://github.com/syrax90/mobaide/compare/server-v0.2.31...server-v0.2.32) (2026-11-23)


### Documentation

* **server:** list the Mobaide Cloud voice languages ([#952](https://github.com/syrax90/mobaide/issues/952)) ([94a6875](https://github.com/syrax90/mobaide/commit/94a6875bc9b9ccab8bd4377cb8431a27e33f75a0))

## [0.2.31](https://github.com/syrax90/mobaide/compare/server-v0.2.30...server-v0.2.31) (2026-11-23)


### Features

* **server,android,ios,web:** drop the daily limits of cloud voice input ([#950](https://github.com/syrax90/mobaide/issues/950)) ([c94e4ad](https://github.com/syrax90/mobaide/commit/c94e4ad45c811b2d3d40b95cf6cc54c16c4e7072))

## [0.2.30](https://github.com/syrax90/mobaide/compare/server-v0.2.29...server-v0.2.30) (2026-11-23)


### Features

* **server,android,ios,web:** add cloud voice input (Mobaide Cloud) ([#948](https://github.com/syrax90/mobaide/issues/948)) ([2bdaa26](https://github.com/syrax90/mobaide/commit/2bdaa26a96932689ddcc38e11f26a8aa218b1fde))

## [0.2.29](https://github.com/syrax90/mobaide/compare/server-v0.2.28...server-v0.2.29) (2026-11-20)


### Bug Fixes

* **server:** redact WebSocket tokens in uvicorn log lines ([#920](https://github.com/syrax90/mobaide/issues/920)) ([174c597](https://github.com/syrax90/mobaide/commit/174c59764ab85e401a2caf4d341bce91e4918cae))

## [0.2.28](https://github.com/syrax90/mobaide/compare/server-v0.2.27...server-v0.2.28) (2026-11-20)


### Features

* **server:** name more agents in page titles and add sitemap lastmod ([#918](https://github.com/syrax90/mobaide/issues/918)) ([8a30a1a](https://github.com/syrax90/mobaide/commit/8a30a1ac5f585ad62d1a21683fb563e4d41d77ca))

## [0.2.27](https://github.com/syrax90/mobaide/compare/server-v0.2.26...server-v0.2.27) (2026-11-17)


### Features

* **agent,server,android,ios,web:** support Junie CLI as a managed agent ([#890](https://github.com/syrax90/mobaide/issues/890)) ([ab85eda](https://github.com/syrax90/mobaide/commit/ab85eda88db22fc10947cd1d6b99287e5c785ae0))

## [0.2.26](https://github.com/syrax90/mobaide/compare/server-v0.2.25...server-v0.2.26) (2026-11-14)


### Features

* **agent,server,android,ios,web:** support Cursor CLI as a managed agent ([#878](https://github.com/syrax90/mobaide/issues/878)) ([5f6675a](https://github.com/syrax90/mobaide/commit/5f6675aa4a00b33540af54d8923524b7714be9ff))
* **agent,server,android,ios,web:** support GitHub Copilot CLI as a managed agent ([#870](https://github.com/syrax90/mobaide/issues/870)) ([bc37af4](https://github.com/syrax90/mobaide/commit/bc37af4e994114a10ce981338e208af92f94d5b9))
* **agent,server,android,ios,web:** support OpenCode sessions in the chat and the terminal ([#868](https://github.com/syrax90/mobaide/issues/868)) ([8ddd476](https://github.com/syrax90/mobaide/commit/8ddd4766010575519f134a8ed94457ce67776609))
* **agent,server,android,ios,web:** support Pi as a managed agent ([#879](https://github.com/syrax90/mobaide/issues/879)) ([fd738e2](https://github.com/syrax90/mobaide/commit/fd738e2c9866fdf9d436a17c6ade3eb84554eb43))

## [0.2.25](https://github.com/syrax90/mobaide/compare/server-v0.2.24...server-v0.2.25) (2026-11-11)


### Features

* **agent,server,android,ios,web:** notifications for Codex, Antigravity, Terminal sessions and failed turns ([#858](https://github.com/syrax90/mobaide/issues/858)) ([f22e0be](https://github.com/syrax90/mobaide/commit/f22e0bee88f2d989f962bb36c41f0f55dc9f8831))

## [0.2.24](https://github.com/syrax90/mobaide/compare/server-v0.2.23...server-v0.2.24) (2026-11-10)


### Features

* **agent,web,android,ios:** ACP chat sessions for Claude Code and Antigravity ([#849](https://github.com/syrax90/mobaide/issues/849)) ([535ada1](https://github.com/syrax90/mobaide/commit/535ada1555cd5e187122a27acb9038327b46d98a))


### Documentation

* show the ACP chat UI on the website and README ([#852](https://github.com/syrax90/mobaide/issues/852)) ([a2293e2](https://github.com/syrax90/mobaide/commit/a2293e2cc143a614eaa5b7f596c71f95765debad))

## [0.2.23](https://github.com/syrax90/mobaide/compare/server-v0.2.22...server-v0.2.23) (2026-11-08)


### Features

* **server:** host agent release files on the relay ([#836](https://github.com/syrax90/mobaide/issues/836)) ([17e9f12](https://github.com/syrax90/mobaide/commit/17e9f12d2fae077bc45e24bbb62edbe19228e0cd))


### Bug Fixes

* **agent,server:** download the voice model from our R2 mirror, not GitHub ([#839](https://github.com/syrax90/mobaide/issues/839)) ([04c4c6c](https://github.com/syrax90/mobaide/commit/04c4c6c65ac65b29fccceae9defc8764a2bd543e))

## [0.2.22](https://github.com/syrax90/mobaide/compare/server-v0.2.21...server-v0.2.22) (2026-11-08)


### Features

* **agent,web,android,ios,server:** AI cleanup of dictated text ([#835](https://github.com/syrax90/mobaide/issues/835)) ([596856d](https://github.com/syrax90/mobaide/commit/596856d50924c51145047a58f6e2f97e3d3a2306))
* **server:** add GitHub repo icon to the mobaide.com header ([#825](https://github.com/syrax90/mobaide/issues/825)) ([8a5ee7e](https://github.com/syrax90/mobaide/commit/8a5ee7ee268e5c4377e8fd11c36d3be18d3b82ed))


### Documentation

* show any CLI AI agent on the README and OG card ([#830](https://github.com/syrax90/mobaide/issues/830)) ([272eff9](https://github.com/syrax90/mobaide/commit/272eff9ea042f2bac2883750c74d95ab151769cf))

## [0.2.21](https://github.com/syrax90/claude_mobile/compare/server-v0.2.20...server-v0.2.21) (2026-11-05)


### Bug Fixes

* **deploy:** take the client IP from Cf-Connecting-Ip, not X-Forwarded-For ([ac8e164](https://github.com/syrax90/claude_mobile/commit/ac8e164d9454548376479628ea5c954de70565d0))
* **deploy:** take the client IP from Cf-Connecting-Ip, not X-Forwarded-For ([981fb45](https://github.com/syrax90/claude_mobile/commit/981fb45a5f4b9d8200ef4d9c3664d652d2f8b2b1)), closes [#791](https://github.com/syrax90/claude_mobile/issues/791)
* **server:** throttle password sign-in and require 8+ char passwords ([c40f660](https://github.com/syrax90/claude_mobile/commit/c40f6604595d8063a1b13da2a9410ceac3941c59))
* **server:** throttle password sign-in and require 8+ char passwords ([03773e0](https://github.com/syrax90/claude_mobile/commit/03773e0b42f4ad7044fdcc278efec169682f4268))
* **server:** validate register email and rate limit verification mail ([4f79a5c](https://github.com/syrax90/claude_mobile/commit/4f79a5c5f152c3eea19c63ce11d207ea303c938b))
* **server:** validate register email and rate limit verification mail ([b9eee0b](https://github.com/syrax90/claude_mobile/commit/b9eee0b41298a8359e7f07978ba21eb5ef02af4d))

## [0.2.20](https://github.com/syrax90/claude_mobile/compare/server-v0.2.19...server-v0.2.20) (2026-11-04)


### Features

* drag-to-reorder projects and agents in the new-session wizard ([5ef2a0f](https://github.com/syrax90/claude_mobile/commit/5ef2a0ffa5d135fe81819bf53c04186aaab6118f))
* drag-to-reorder projects and agents in the new-session wizard ([2182e09](https://github.com/syrax90/claude_mobile/commit/2182e0917636f9d520a33fe3d84b2c41fc8f0b03))


### Documentation

* rewrite the README for public visitors ([9ea850d](https://github.com/syrax90/claude_mobile/commit/9ea850dbdb4d9e8eec7e197becaf2591f23e6c13))

## [0.2.19](https://github.com/syrax90/claude_mobile/compare/server-v0.2.18...server-v0.2.19) (2026-10-30)


### Features

* **android,ios:** ask for a store rating after the 3rd good session ([32d0505](https://github.com/syrax90/claude_mobile/commit/32d050568c9616c455a9503e97780c62f01870da))
* **android,ios:** ask for a store rating after the 3rd good session ([2a89f07](https://github.com/syrax90/claude_mobile/commit/2a89f076820fc2b7943f3a601e354663e3305f66))
* **server:** add a voice input page to the website ([1ddd5cd](https://github.com/syrax90/claude_mobile/commit/1ddd5cd32aace54d9c8c65ed408dcbe9dfe1b6ee))
* **server:** add a voice input page to the website ([d5a08e3](https://github.com/syrax90/claude_mobile/commit/d5a08e329edb702e23b502a59e636d72884da1bd))
* **server:** add feature-card icons and a Git management card to the landing page ([a92511b](https://github.com/syrax90/claude_mobile/commit/a92511bf95f81c454201f5b3b8a4be5cf1a3058b))
* **server:** feature-card icons and a Git management card on the landing page ([ac7c9f2](https://github.com/syrax90/claude_mobile/commit/ac7c9f2f527b80aeeb51d7a4fda20bac3d286cc8))
* **server:** let the voice card replace the browser card on the landing page ([237d042](https://github.com/syrax90/claude_mobile/commit/237d042f7b060b1a25ec5c3c6314148184292a1b))
* **server:** show real voice input screenshots on the voice page ([8e985a2](https://github.com/syrax90/claude_mobile/commit/8e985a297d3022e9eb1ad0b2d3dea1e7ebcfba26))


### Bug Fixes

* **agent,server:** stop the unpaired-agent pairing loop and cap anonymous initiate per IP ([14bc4de](https://github.com/syrax90/claude_mobile/commit/14bc4de477d2fba1dd9ef9aabf459ed0802bcea9))
* **agent,server:** stop the unpaired-agent pairing loop and cap anonymous initiate per IP ([6b72528](https://github.com/syrax90/claude_mobile/commit/6b72528939746f3332bfbb01b670663565a2f1d9))
* **android,ios:** confirm before stopping a session from the list ([5bc3a88](https://github.com/syrax90/claude_mobile/commit/5bc3a88aaea2fa34a0d8092456ec60c5a180f7d7))
* **server,android,ios,web:** let abandoned unverified signups register again ([a1f3f94](https://github.com/syrax90/claude_mobile/commit/a1f3f9425134f4e474fb5aa7bc9aa8a7da2762c7))
* **server,android,ios,web:** let abandoned unverified signups register again ([223ba7f](https://github.com/syrax90/claude_mobile/commit/223ba7f11d276469fa4d88ea45d65d2a51df4432))
* **server:** age admin cookies by the admin TTL ([557c1b1](https://github.com/syrax90/claude_mobile/commit/557c1b1c0d7973956a86f29d98d9398feeab9082))
* **server:** close revoke races in refresh and token mint ([70455c5](https://github.com/syrax90/claude_mobile/commit/70455c5dff71d51bd81bdd76b25a83578f4bafb8))
* **server:** give mobile and dashboard tokens finite default lifetimes ([5d871e6](https://github.com/syrax90/claude_mobile/commit/5d871e6e898c4bcadaa33eda63a89f3da68883b9))
* **server:** give mobile and dashboard tokens finite default lifetimes ([ed2a141](https://github.com/syrax90/claude_mobile/commit/ed2a1415c068a76261a5e5685a542b022674e220))
* **server:** judge a refreshed session by its sign-in time ([7202a30](https://github.com/syrax90/claude_mobile/commit/7202a303e3e2b688a2d16a98272c10db57639e37))
* **server:** keep device revocations through account deletion and socket setup ([13f1164](https://github.com/syrax90/claude_mobile/commit/13f1164483f2bc3d6bbd1ceafab052e885d1433d))
* **server:** make device revoke stop already-issued tokens ([18fa46e](https://github.com/syrax90/claude_mobile/commit/18fa46e108204db7903cea9eecfa3943169acdf1))
* **server:** make device revoke stop already-issued tokens ([746321a](https://github.com/syrax90/claude_mobile/commit/746321a712439ced89dde62682c61ceff721b1cb))
* **server:** sign out a session that names another device ([6775b6e](https://github.com/syrax90/claude_mobile/commit/6775b6e216a79e8ef1e31bd26f94a7ebd1b6b0c2))

## [0.2.18](https://github.com/syrax90/claude_mobile/compare/server-v0.2.17...server-v0.2.18) (2026-10-23)


### Features

* opt-in on-PC voice input in the agent and Android, iOS and web clients ([#736](https://github.com/syrax90/claude_mobile/issues/736), [#737](https://github.com/syrax90/claude_mobile/issues/737)) ([7fb5482](https://github.com/syrax90/claude_mobile/commit/7fb5482a39eb2a7d4fd33e84c05e3237f23ec175))

## [0.2.17](https://github.com/syrax90/claude_mobile/compare/server-v0.2.16...server-v0.2.17) (2026-10-15)


### Features

* let removing an agent also uninstall it from its host ([f2addc4](https://github.com/syrax90/claude_mobile/commit/f2addc424dd34644e34000a360705497431b03d8))
* let removing an agent also uninstall it from its host ([51d77ac](https://github.com/syrax90/claude_mobile/commit/51d77ac05d19d51a39754bf8f7e94a57984ae25f))

## [0.2.16](https://github.com/syrax90/claude_mobile/compare/server-v0.2.15...server-v0.2.16) (2026-09-30)


### Features

* **server:** add Git changes screenshots to the landing page ([f5a6db4](https://github.com/syrax90/claude_mobile/commit/f5a6db48e30656522dff3c756d4532644cb752ef))
* **server:** add Git changes screenshots to the landing page ([082df8b](https://github.com/syrax90/claude_mobile/commit/082df8bfe1915344877535b30accf5e55a89c5fd))
* **server:** name the developer in the landing page footer ([8515e39](https://github.com/syrax90/claude_mobile/commit/8515e39858f2f426426f9e7434b3e0f2ea6b764f))
* **server:** name the developer in the landing page footer ([d229e8f](https://github.com/syrax90/claude_mobile/commit/d229e8f020f737752e7e57f335ca40df78caac35))

## [0.2.15](https://github.com/syrax90/claude_mobile/compare/server-v0.2.14...server-v0.2.15) (2026-09-04)


### Features

* in-app "Agent paired" conversion via Firebase Analytics (Stage 5) ([50a74de](https://github.com/syrax90/claude_mobile/commit/50a74dea63f69efbc447dee2252ef22b2b30604e))
* **server:** broadcast account.first_agent_paired and expose first_paired_at on GET /api/auth/me ([e26a30d](https://github.com/syrax90/claude_mobile/commit/e26a30dfae7ec6544f7054fb31326954a5540965))
* **server:** show Android and iOS screenshots behind a platform switch ([68fae7d](https://github.com/syrax90/claude_mobile/commit/68fae7d4338d4aebaea6e34b18af2a1ce87678b1))
* **server:** show Android and iOS screenshots behind a platform switch ([5dd449e](https://github.com/syrax90/claude_mobile/commit/5dd449ea918aaad06776f9f1941cce4f9fd1c6c1))
* **server:** upload an "Agent paired" Google Ads conversion on first pairing ([c4514bb](https://github.com/syrax90/claude_mobile/commit/c4514bbadf249cddaf325641981c7e048b55ddb9))
* **server:** upload an "Agent paired" Google Ads conversion on first pairing ([ba949b0](https://github.com/syrax90/claude_mobile/commit/ba949b0d59d977e53a6f0efc2d76734a566dead9))


### Bug Fixes

* **ios:** keep the conversion state out of backups and device transfers ([6958dbf](https://github.com/syrax90/claude_mobile/commit/6958dbfe8d4f0730168d6ccd28e758895f98ecd3))
* **server:** bind ad consent to the visitor's network, revalidate before retries, guard late consent responses ([615d99e](https://github.com/syrax90/claude_mobile/commit/615d99e9983f3c0e573af0c1c8e5d0e197a7c097))
* **server:** cap ad-attribution retention by sign-up, purge before resume, never renew the consent cookie ([b9a510c](https://github.com/syrax90/claude_mobile/commit/b9a510c08d05651b7096c46061860c3e3595b264))
* **server:** dedupe re-sent conversions, defer uploads on refused credentials, reject a 200 without a request id ([a1fbfd3](https://github.com/syrax90/claude_mobile/commit/a1fbfd3956abfc6f332099dee03088d224b197cc))
* **server:** give the selected platform tab a 3:1 state indicator ([6456605](https://github.com/syrax90/claude_mobile/commit/6456605f6e2408bf68df253d69cf65935624852a))
* **server:** hold the ads transport lock through a cancelled request ([0e84c0c](https://github.com/syrax90/claude_mobile/commit/0e84c0ca2c35da4cce84d2b42c6baaa8e2b53705))
* **server:** issue the ad-attribution cookie server-side, signed and same-origin only ([22f8818](https://github.com/syrax90/claude_mobile/commit/22f88187875b622d3c54d3079cbc322630056b7e))
* **server:** move the "Agent paired" conversion upload to the Data Manager API ([4a1810a](https://github.com/syrax90/claude_mobile/commit/4a1810a86d57603ffc1af447ea746669cc953444))
* **server:** move the "Agent paired" conversion upload to the Data Manager API ([14f0064](https://github.com/syrax90/claude_mobile/commit/14f006406253930caf40d76110d66ccbbc02b922))
* **server:** propagate consent withdrawal, trust Cloudflare edges, revalidate under the send lock, match the click window ([7c7d30b](https://github.com/syrax90/claude_mobile/commit/7c7d30b54dceaa8fbda04cbeb035207cad800b11))
* **server:** run status GETs under the send lock, key transaction ids on the microsecond pairing instant ([810cad6](https://github.com/syrax90/claude_mobile/commit/810cad6d98cd05b5549eb44ada19e0d75041762a))
* **server:** treat a desktop-mode iPad as iOS in the screenshot switch ([321e183](https://github.com/syrax90/claude_mobile/commit/321e18311f38582f61be7b9e0cd38d74246957a0))


### Documentation

* **server:** describe the apps' Firebase measurement in the privacy policy and landing copy ([e780faa](https://github.com/syrax90/claude_mobile/commit/e780faa663c444292e443f8fd685b43de4cbd10c))

## [0.2.14](https://github.com/syrax90/claude_mobile/compare/server-v0.2.13...server-v0.2.14) (2026-08-30)


### Bug Fixes

* **server:** fire the Page view conversion event on the landing page ([13aa709](https://github.com/syrax90/claude_mobile/commit/13aa709b1868fc9b02d895ffe72e768abf0d942b))
* **server:** fire the Page view conversion event on the landing page ([f10672e](https://github.com/syrax90/claude_mobile/commit/f10672e9db00df1aab082fa5b93b9baf879e8fe8))

## [0.2.13](https://github.com/syrax90/claude_mobile/compare/server-v0.2.12...server-v0.2.13) (2026-08-27)


### Features

* **server:** add consent-gated Google Ads tag to the landing page ([dae3b8a](https://github.com/syrax90/claude_mobile/commit/dae3b8ae8a9815b458bbb0e0a3ab5e8d1ede6964))
* **server:** address Codex review on the consent-gated Ads tag ([9815e8b](https://github.com/syrax90/claude_mobile/commit/9815e8b4349bb67028de41d1ae964f3c811339f1))
* **server:** consent-gated Google Ads tag on the landing page ([9272387](https://github.com/syrax90/claude_mobile/commit/9272387fe983dadaa0471f719dce8a64fc3dfa6f))
* **server:** one-click consent withdrawal for the Ads tag ([d5ef0eb](https://github.com/syrax90/claude_mobile/commit/d5ef0eb0eebf7adf6c4a87eca0e145d7cb1b1ffd))
* **server:** paginate and sort the admin dashboard users table ([398c220](https://github.com/syrax90/claude_mobile/commit/398c2208ab65f99004df1fc1896ddaf3cd03ea01))
* **web,central_server:** retire portal auth, point Sign in at the web app ([c8183c5](https://github.com/syrax90/claude_mobile/commit/c8183c59154ea089d78f59655db5f79e049d67da))
* **website:** add copy buttons to the install one-liners ([2a26162](https://github.com/syrax90/claude_mobile/commit/2a26162adf441f5a9a37de27422205dc30fc0b9f))


### Bug Fixes

* **server:** close the dashboard search/sort race and fold the email search symmetrically ([340dd94](https://github.com/syrax90/claude_mobile/commit/340dd949125154006ea79bd89839f29b46e0be14))
* **server:** serialise the dashboard delete refresh behind in-flight panel requests ([6046cb0](https://github.com/syrax90/claude_mobile/commit/6046cb0fffbb2e0e78022c94c1685213ed21dac1))
* **web,central_server:** retire portal auth, point Sign in at the web app ([3608e64](https://github.com/syrax90/claude_mobile/commit/3608e649833ae1e793449e4f0fa9f6ea7a9e71c6))
* **web:** keep the browser signed in after the last tab closes ([faabf10](https://github.com/syrax90/claude_mobile/commit/faabf103df5ba2b7241e221e430d9a08edf9a77c))
* **website:** add copy buttons to the install one-liners ([db460f7](https://github.com/syrax90/claude_mobile/commit/db460f799267a92e95c064fb783d192aa1cd3ac3))
* **website:** drop the direct/LAN mode claims from the landing page ([9246e47](https://github.com/syrax90/claude_mobile/commit/9246e47e67edf76c7189977f153d454afb1979e3))
* **website:** drop the direct/LAN mode claims from the landing page ([323be3c](https://github.com/syrax90/claude_mobile/commit/323be3cf43672ab8f4be5a8d6e34bc19bf6bcf12))
* **website:** harden the copy button against a stale-write race ([591f056](https://github.com/syrax90/claude_mobile/commit/591f056c3d562bc039eb80806837039fc4c8812d))
* **website:** keep the "by default" qualifier on the agent bind address ([7a7c61d](https://github.com/syrax90/claude_mobile/commit/7a7c61da8c37fc567532a7c2ec752c61d813da32))


### Performance Improvements

* **server:** compute the dashboard last-activity sort key only for that sort ([54e3e47](https://github.com/syrax90/claude_mobile/commit/54e3e4713947a2305d0b0949a15eb1dbab023e78))

## [0.2.12](https://github.com/syrax90/claude_mobile/compare/server-v0.2.11...server-v0.2.12) (2026-08-13)


### Features

* **central_server,mobaide_agent,web,android,ios:** reversed device-code pairing + account trust-key pin (CLA-199) ([6e56f2f](https://github.com/syrax90/claude_mobile/commit/6e56f2f00a3ee8e22825ed18b7b13dc3e9d95cd1))
* purge per-agent recent custom paths on sign-out/account deletion (CLA-258) ([8d7b5a3](https://github.com/syrax90/claude_mobile/commit/8d7b5a3a5f1188c9b431a9ae51c4837552030f4e))


### Bug Fixes

* **central_server,mobaide_agent,web:** reserve before pairing, keep the nonce, expire locally ([153fee4](https://github.com/syrax90/claude_mobile/commit/153fee4180b381e090b250273e3ff7eb44fce617))
* **central_server,mobaide_agent:** gate the confirm on terminal approval, drop the rotated tunnel ([956630c](https://github.com/syrax90/claude_mobile/commit/956630c37eeee1da487321535364056b72f9d8a0))
* **central_server:** clear push tokens when scheduled account deletion starts (CLA-128) ([e65fa36](https://github.com/syrax90/claude_mobile/commit/e65fa36993f6600aac8f92760cb62795ccb06348))
* **central_server:** clear push tokens when scheduled account deletion starts (CLA-128) ([7b7b9e1](https://github.com/syrax90/claude_mobile/commit/7b7b9e13316d87f4e612bd47275c388fb9454904))


### Documentation

* **privacy:** fix factual claims added in this PR (CLA-258) ([a5e577b](https://github.com/syrax90/claude_mobile/commit/a5e577b256ceb9e35338e3cda28e743daf184488))

## [0.2.11](https://github.com/syrax90/claude_mobile/compare/server-v0.2.10...server-v0.2.11) (2026-08-09)


### Features

* **central_server:** add Cross-Origin-Opener-Policy and Permissions-Policy headers ([538db80](https://github.com/syrax90/claude_mobile/commit/538db8083a866db9e4130677d34aa9a5f7daffab))
* **web,central_server:** Sign in with Apple on the SPA and portal (CLA-198) ([edd1c59](https://github.com/syrax90/claude_mobile/commit/edd1c59fcc5ed9be14f93bdff5b5c87ef152c0af))


### Bug Fixes

* **ios,central_server:** stop stale attention alerts from re-firing on app open ([79d3dd1](https://github.com/syrax90/claude_mobile/commit/79d3dd191ed5f3f6d971839eee92513d560103d4))
* **ios,central_server:** stop stale attention alerts from re-firing on app open ([8d786c4](https://github.com/syrax90/claude_mobile/commit/8d786c4e0fbbf0970edb156b7244725427489ce4))

## [0.2.10](https://github.com/syrax90/claude_mobile/compare/server-v0.2.9...server-v0.2.10) (2026-08-03)


### Features

* **server:** app.mobaide.com origin + relay readiness (CLA-189 / WEB-02) ([83b303e](https://github.com/syrax90/claude_mobile/commit/83b303eaebee471db7dc8ac5b06c13a1501124ee))
* **web:** auth & account — email/password + Google Sign-In, dual-axis tokens, devices, account deletion (CLA-190) ([7ab4df6](https://github.com/syrax90/claude_mobile/commit/7ab4df654dae97cf326c1679329c8864b53b8606))


### Bug Fixes

* **server,web:** address Codex review on CLA-190 — schema migration, refresh races, GIS recovery ([a25c44f](https://github.com/syrax90/claude_mobile/commit/a25c44ff1d0803b4ca79352e742cd0b92cd75a84))
* **server,web:** address Codex review round 2 on CLA-190 — cross-account session, grace copy, resend cooldown ([e9e7bb6](https://github.com/syrax90/claude_mobile/commit/e9e7bb6eb0b53a9d068cd70c836be5826ab8d138))
* **server,web:** address Codex review round 4 on CLA-190 — alembic mirror, iOS UA detection, delete copy ([622b5e7](https://github.com/syrax90/claude_mobile/commit/622b5e7fb4e4806030e5875f608d561e45f7b8e8))
* **server:** address Codex review round 1 on CLA-189 relay readiness ([4b8935b](https://github.com/syrax90/claude_mobile/commit/4b8935b2e79b6b9be9a38761517b3c82a77da8aa))
* **server:** address Codex review round 2 on CLA-189 relay readiness ([e62fc46](https://github.com/syrax90/claude_mobile/commit/e62fc46454ed9a9dabef25d832440471a351a0f4))

## [0.2.9](https://github.com/syrax90/claude_mobile/compare/server-v0.2.8...server-v0.2.9) (2026-07-31)


### Bug Fixes

* **central_server:** widen verification code input field ([7d9eb4b](https://github.com/syrax90/claude_mobile/commit/7d9eb4be1741f85f0cb06c275d3f15e0ecaad312))
* **central_server:** widen verification code input field ([8d50bac](https://github.com/syrax90/claude_mobile/commit/8d50bace3a911fb09965196b8cddde713f1aeb8b))

## [0.2.8](https://github.com/syrax90/claude_mobile/compare/server-v0.2.7...server-v0.2.8) (2026-07-30)


### Features

* **central_server:** adopt site-wide security headers and CSP ([32a53a1](https://github.com/syrax90/claude_mobile/commit/32a53a1941df5783b5657db359a135e8f519cac9))
* **central_server:** adopt site-wide security headers and CSP ([50f70c3](https://github.com/syrax90/claude_mobile/commit/50f70c3b7143cbd2e1b56711da1044b82426bd0e))
* **marketing:** serve pixel-styled mobaide.com landing page from central_server ([17bfeb8](https://github.com/syrax90/claude_mobile/commit/17bfeb870506139777ea7eaa908b7a1a8a2bf217))
* **marketing:** serve pixel-styled mobaide.com landing page from central_server ([ac41546](https://github.com/syrax90/claude_mobile/commit/ac415469844761d70c3baa7449f8a5aaf4b3404d))
* **portal:** restyle the web portal to the marketing pixel design system ([f9c0913](https://github.com/syrax90/claude_mobile/commit/f9c0913deeced170c010cfd7ee5f85e418f8e29d))
* **portal:** restyle the web portal to the marketing pixel design system ([0fe82aa](https://github.com/syrax90/claude_mobile/commit/0fe82aa38cb7de1a82ee4614c3dea1e02e6cbe8a))


### Bug Fixes

* **legal:** add support@mobaide.com to the privacy policy ([951311b](https://github.com/syrax90/claude_mobile/commit/951311be4f19074680c3cebb7bdf158a310efc9f))
* **legal:** add support@mobaide.com to the privacy policy ([47412af](https://github.com/syrax90/claude_mobile/commit/47412af86955aae389b0cd57869bab20a9c9e50a))
* **marketing:** correct false landing-page claims and cache versioning from PR review ([fa8849c](https://github.com/syrax90/claude_mobile/commit/fa8849c21423a885771935518c758a447873f015))
* **marketing:** keep the deletion page crawlable, scope README's WSS claim ([8f21cf3](https://github.com/syrax90/claude_mobile/commit/8f21cf310f4503c9bbb1f6a1bb570dae878c5937))
* **marketing:** scope the TLS claim to relay mode, hash the whole asset tree ([479f21a](https://github.com/syrax90/claude_mobile/commit/479f21aa23237362b5574fdf4f45e155d9a2a86f))
* **security:** gate /api/health agent counts behind admin auth ([dbcb596](https://github.com/syrax90/claude_mobile/commit/dbcb596a802dd575bcbf3fd6ec3737aa5a91fc0e))
* **security:** gate /api/health agent counts behind admin auth ([d19d61e](https://github.com/syrax90/claude_mobile/commit/d19d61ec3a1c4d195b8b048f82e9a8c019b33146))

## [0.2.7](https://github.com/syrax90/claude_mobile/compare/server-v0.2.6...server-v0.2.7) (2026-07-29)


### Bug Fixes

* **agent:** gate OpenAPI docs and default-deny undocumented admin/internal routes ([4406c0e](https://github.com/syrax90/claude_mobile/commit/4406c0efc7e8026d73c2f52f45df86d5522f03bd))
* **security:** gate OpenAPI docs and default-deny undocumented admin/internal routes ([fee5d16](https://github.com/syrax90/claude_mobile/commit/fee5d16a6bd025873d5b1159904aa214c82afe47))

## [0.2.6](https://github.com/syrax90/claude_mobile/compare/server-v0.2.5...server-v0.2.6) (2026-07-28)


### Features

* **agent:** add account-scoped custom AI agent types registry (CLA-153) ([e3372d1](https://github.com/syrax90/claude_mobile/commit/e3372d10aaeebeae141160ab6dba694989c43d87))
* **backend:** add account-scoped custom AI agent types registry (CLA-153) ([dd061d1](https://github.com/syrax90/claude_mobile/commit/dd061d1a53b364abe73510c07c0e61151f97ab56))
* **ios:** add custom keyboard shortcut chord picker and synced saved shortcuts (CLA-136, CLA-138) ([a226562](https://github.com/syrax90/claude_mobile/commit/a22656231b91c38e322b35a3f8ade9667df10da0))
* **ios:** add custom keyboard shortcut chord picker and synced saved shortcuts (CLA-136, CLA-138) ([3ab4788](https://github.com/syrax90/claude_mobile/commit/3ab47884cfcb4f90b8b894c3e06e52b7379a4d4e))


### Bug Fixes

* **backend:** gate custom agent-type launch on live tunnel version, reject embedded NUL ([beab1ad](https://github.com/syrax90/claude_mobile/commit/beab1ad243b1d3903f4c3aae5bef41d6b19ce06d))
* **backend:** roll back aborted custom-agent-type/shortcut writes and fix 409 body shape ([fa1fee6](https://github.com/syrax90/claude_mobile/commit/fa1fee6fe589c7e8abeba6618b39187c67210137))

## [0.2.5](https://github.com/syrax90/claude_mobile/compare/server-v0.2.4...server-v0.2.5) (2026-07-24)


### Bug Fixes

* **central-server:** close template tombstone resurrection race in update/touch ([46a59e3](https://github.com/syrax90/claude_mobile/commit/46a59e3936e5c5e60e736066e9be6e8c988ee9b8))
* **central-server:** close template tombstone resurrection race in update/touch ([e243061](https://github.com/syrax90/claude_mobile/commit/e24306109b4394f820ae0956d48ade57559d4015))
* **central-server:** make mobile device registry last-login-wins ([42e9e37](https://github.com/syrax90/claude_mobile/commit/42e9e37f1fdce5652a09b9bab505285ac47188bd))
* **central-server:** make mobile device registry last-login-wins ([060e5b2](https://github.com/syrax90/claude_mobile/commit/060e5b2a0af97514f23275247df0c12d0f578287))

## [0.2.4](https://github.com/syrax90/claude_mobile/compare/server-v0.2.3...server-v0.2.4) (2026-07-22)


### Features

* add persistent named custom shortcut buttons synced via central server ([8ed089a](https://github.com/syrax90/claude_mobile/commit/8ed089abd66bcaa404559ee4d1840636aa659359))
* add persistent named custom shortcut buttons synced via central server ([04bde6f](https://github.com/syrax90/claude_mobile/commit/04bde6fb0738973d4eadab5ec7398b91823b3d9d))


### Bug Fixes

* address third Codex review round for saved shortcut buttons (CLA-137) ([740dd2f](https://github.com/syrax90/claude_mobile/commit/740dd2fc018315f0ee179edbfdb4f0ea913787b8))
* resolve review findings for custom shortcut persistence (CLA-137) ([4b90ef2](https://github.com/syrax90/claude_mobile/commit/4b90ef28ceef21993d9ff193d4e83e4356ff1e36))
* **server:** close TOCTOU window in update_user_shortcut_name readback ([45e950a](https://github.com/syrax90/claude_mobile/commit/45e950a27a585385aee8d3b3618353d69b057dd4))

## [0.2.3](https://github.com/syrax90/claude_mobile/compare/server-v0.2.2...server-v0.2.3) (2026-07-11)


### Features

* **ios,server:** onboarding UI (6 screens), Google Sign-In + Sign in with Apple, /api/auth/apple ([46656a9](https://github.com/syrax90/claude_mobile/commit/46656a93520db5d1ed5b013d9b490b67d6294dd8))
* **ios,server:** onboarding UI (6 screens), Google Sign-In + Sign in with Apple, /api/auth/apple ([4cad459](https://github.com/syrax90/claude_mobile/commit/4cad459db29c09e76d6495237c583323b6329a99))
* **push:** APNs push pipeline for session attention (CLA-106 / iOS-10) ([14178f4](https://github.com/syrax90/claude_mobile/commit/14178f4ae572f2259151b27c6c49b7092b6d5e1f))
* **push:** APNs push pipeline for session attention (CLA-106 / iOS-10) ([a1f2877](https://github.com/syrax90/claude_mobile/commit/a1f2877251ef9350c99fdade5504c6d13b0007da))


### Bug Fixes

* **central_server:** allow PATCH through relay mobile proxy ([65f45c6](https://github.com/syrax90/claude_mobile/commit/65f45c6c2d0dc00b0626a6d11b8e674c2a8ad894))
* **central_server:** allow PATCH through relay mobile proxy ([0a9a7a5](https://github.com/syrax90/claude_mobile/commit/0a9a7a5c3216069c4ef7e0abbd21bfb8ca2eb456))

## [0.2.2](https://github.com/syrax90/claude_mobile/compare/server-v0.2.1...server-v0.2.2) (2026-06-30)


### Features

* **central_server:** add MOBAIDE_ENV=test selector (CLA-76) ([3d25b11](https://github.com/syrax90/claude_mobile/commit/3d25b11af914993ce3093b2e12cb726e79f9006b))

## [0.2.1](https://github.com/syrax90/claude_mobile/compare/server-v0.2.0...server-v0.2.1) (2026-06-29)


### Documentation

* **privacy:** disclose OpenAI Codex as a third-party data recipient ([680957b](https://github.com/syrax90/claude_mobile/commit/680957b7a922150b7707cac3718faef9f2ca1bf0))
* **privacy:** disclose OpenAI Codex data handling in privacy policy ([c9ded5b](https://github.com/syrax90/claude_mobile/commit/c9ded5bb433aa148bba64d8369671fd7f2425a8f))
* **privacy:** drop "optional" framing for Codex ([144fac2](https://github.com/syrax90/claude_mobile/commit/144fac2f79cd0d92427b4bc00cccc841be64e7bc))

## [0.2.0](https://github.com/syrax90/claude_mobile/compare/server-v0.1.18...server-v0.2.0) (2026-06-26)


### ⚠ BREAKING CHANGES

* **sessions:** wire protocol bumped 5→6. The claude_options envelope field changed shape: dropped max_effort (bool); added model (str), effort (str|null), fast_mode (bool), ultracode (bool), append_system_prompt (str|null). Any relay or client built against proto 5 will fail the version handshake with a proto 6 agent. New sessions default to effort="high" instead of always "max".

### Features

* **sessions:** replace Claude max-effort toggle with model + effort controls (CLA-84) ([3b52a46](https://github.com/syrax90/claude_mobile/commit/3b52a46439d066fc15c95fbd8084d84b79bf195e))


### Bug Fixes

* **android:** Replace the boolean Max effort toggle with rich Claude session controls (CLA-84) ([3b052b1](https://github.com/syrax90/claude_mobile/commit/3b052b1cda8438c98b9375128ac378612c97f46c))

## [0.1.18](https://github.com/syrax90/claude_mobile/compare/server-v0.1.17...server-v0.1.18) (2026-06-24)


### Documentation

* **privacy:** disclose in-app Help & Support data flows (CLA-67) ([c22abac](https://github.com/syrax90/claude_mobile/commit/c22abac01e9e09e4fd123be18d62c79f1118a660))
* **privacy:** disclose in-app Help & Support data flows (CLA-67) ([6fa0e16](https://github.com/syrax90/claude_mobile/commit/6fa0e164d2c7027a8104914d5080559a2fb8e24e))

## [0.1.17](https://github.com/syrax90/claude_mobile/compare/server-v0.1.16...server-v0.1.17) (2026-06-23)


### Features

* **agent:** generalize CLI launch abstraction and add Codex CLI support (CLA-68) ([de719f2](https://github.com/syrax90/claude_mobile/commit/de719f27d013f277ede0bac900ca4ff8bd4fb59d))
* **agent:** generalize CLI launch abstraction and add Codex CLI support (CLA-68) ([f9c0d83](https://github.com/syrax90/claude_mobile/commit/f9c0d8375d5a5106cb78561881b9cb93b8c584b3))

## [0.1.16](https://github.com/syrax90/claude_mobile/compare/server-v0.1.15...server-v0.1.16) (2026-06-19)


### Bug Fixes

* **agent:** add `re-pair --fresh` to recover from missing-agent 404 ([8db9e00](https://github.com/syrax90/claude_mobile/commit/8db9e0058de2c46f7fb98dbd34caf35a011e08e4))
* **pairing:** add `re-pair --fresh` to recover from missing-agent 404 ([a6b261a](https://github.com/syrax90/claude_mobile/commit/a6b261a6fe6b02be6cc173c88222333a2fe1095c))

## [0.1.15](https://github.com/syrax90/claude_mobile/compare/server-v0.1.14...server-v0.1.15) (2026-06-13)


### Features

* **dashboard:** show email verification status on users page ([b56c971](https://github.com/syrax90/claude_mobile/commit/b56c9717bab4f701aa0ca0f838c9b9ab9d657768))
* **server:** show email verification status on users page ([22a0bb5](https://github.com/syrax90/claude_mobile/commit/22a0bb5b61848bd196be8005839622cccbf30025))


### Performance Improvements

* **central-server:** capacity hardening — WAL tuning, batched heartbeats, bounded argon2, backoff de-escalation, container limits (CLA-65) ([817f3c0](https://github.com/syrax90/claude_mobile/commit/817f3c06596fba2f8bb7ab98c8414db612c13c58))
* **central-server:** SQLite WAL tuning, batched heartbeats, bounded argon2, reconnect backoff de-escalation, container limits (CLA-65) ([814eb2c](https://github.com/syrax90/claude_mobile/commit/814eb2c19f6b84f3529d035f4897dc20d234e0e2))

## [0.1.14](https://github.com/syrax90/claude_mobile/compare/server-v0.1.13...server-v0.1.14) (2026-06-09)


### Features

* **agent:** pop-up notifications when a Claude session awaits input or ends(CLA-64) ([6410cdb](https://github.com/syrax90/claude_mobile/commit/6410cdb50d471709d1aa560a62b8040e516d1d40))
* pop-up notifications when a Claude session awaits input or ends (CLA-64) ([848af44](https://github.com/syrax90/claude_mobile/commit/848af446a8cb6db7c699c34bbfa0a8093ede7271))

## [0.1.13](https://github.com/syrax90/claude_mobile/compare/server-v0.1.12...server-v0.1.13) (2026-06-09)


### Bug Fixes

* **pairing:** release stale device lock and forbid cross-user agent takeover ([01b940c](https://github.com/syrax90/claude_mobile/commit/01b940cf0c9218eedfb63ab3706e72a68cb5672e))
* **pairing:** release stale device lock and forbid cross-user agent takeover ([40392b4](https://github.com/syrax90/claude_mobile/commit/40392b41d02ff780b512aa9de73ef1bbb0b0e6b8))

## [0.1.12](https://github.com/syrax90/claude_mobile/compare/server-v0.1.11...server-v0.1.12) (2026-05-29)


### Bug Fixes

* **android:** remove dead foreground service and its artifacts ([1475656](https://github.com/syrax90/claude_mobile/commit/1475656689a68bdc942fd8f2a3feabd3fd4f2052))
* **android:** remove dead foreground service and its artifacts ([d6d98b3](https://github.com/syrax90/claude_mobile/commit/d6d98b3677f74edfc6ad3fb27216c1e8aecedf85))

## [0.1.11](https://github.com/syrax90/claude_mobile/compare/server-v0.1.10...server-v0.1.11) (2026-05-23)


### Features

* **agent:** self-heal protocol-version mismatch via HTTPS-bootstrap update ([174cd93](https://github.com/syrax90/claude_mobile/commit/174cd936307c53228d8b457e66d910426e9893d7))
* **agent:** self-heal protocol-version mismatch via HTTPS-bootstrap update ([2243d31](https://github.com/syrax90/claude_mobile/commit/2243d31040091f57908092556fb03e36883c5a8d))

## [0.1.10](https://github.com/syrax90/claude_mobile/compare/server-v0.1.9...server-v0.1.10) (2026-05-23)


### Features

* **ui:** rename "Your devices" to "My devices" and add Google logo to sign-in buttons ([657fd92](https://github.com/syrax90/claude_mobile/commit/657fd924ddf2d6e5bc8d39a3b70775922d98a086))


### Bug Fixes

* **android:** rename "Your devices" to "My devices" and add Google logo to sign-in buttons ([bbc4eab](https://github.com/syrax90/claude_mobile/commit/bbc4eab6c4617c47b35e5729b093eab55a200905))
* **android:** replace 256 KB single-frame replay with 4 MB chunked ring buffer (proto v3) ([b1740e9](https://github.com/syrax90/claude_mobile/commit/b1740e92bbe3fcc77edcf620490ae9000985217b))
* **privacy:** replace narrow 420 px card with article + sticky TOC layout ([9728dc6](https://github.com/syrax90/claude_mobile/commit/9728dc6c61d59a65f88c94e7ddceea434b90d7cd))
* **privacy:** replace narrow 420 px card with article + sticky TOC layout ([a518040](https://github.com/syrax90/claude_mobile/commit/a5180402e6773789903639eeaf98c0ae57a85bf5))
* **replay:** replace 256 KB single-frame replay with 4 MB chunked ring buffer (proto v3) ([bd8bb63](https://github.com/syrax90/claude_mobile/commit/bd8bb633f83e7a6552b0db15f00291b71ec53504))

## [0.1.9](https://github.com/syrax90/claude_mobile/compare/server-v0.1.8...server-v0.1.9) (2026-05-22)


### Features

* self-host privacy policy at /privacy.html and surface links in Android UI ([9eb0b90](https://github.com/syrax90/claude_mobile/commit/9eb0b90c184b13617810b52d08faa9c25b6834dd))
* self-host privacy policy at /privacy.html and surface links in Android UI ([882251b](https://github.com/syrax90/claude_mobile/commit/882251b75e5f32777dfa356ae8906f7f48ed18ca))

## [0.1.8](https://github.com/syrax90/claude_mobile/compare/server-v0.1.7...server-v0.1.8) (2026-05-22)


### Features

* **account-deletion:** user self-service deletion + portal + 14-day grace (CLA-61) ([8fb14dd](https://github.com/syrax90/claude_mobile/commit/8fb14ddb3d18c83dd2c9cae4451ddabeda4bcee1))
* **android:** user self-service deletion + portal + 14-day grace (CLA-61) ([c8ea9cb](https://github.com/syrax90/claude_mobile/commit/c8ea9cb97c4dcf86dfc3967be84611230dfd4c90))
* **devices:** per-install device UUID + user-scoped devices API + "Your devices" screen (CLA-62) ([354fb68](https://github.com/syrax90/claude_mobile/commit/354fb6890ed16de899a1952db81f6fce8d630891))
* **devices:** per-install device UUID + user-scoped devices API + "Your devices" screen (CLA-62) ([60bc57a](https://github.com/syrax90/claude_mobile/commit/60bc57a38aa91f5be0aa14143c70a300205ec93e))
* **portal:** add confirm-password field to signup and reset flows ([e34495a](https://github.com/syrax90/claude_mobile/commit/e34495aceca8b52e53008d2a822ccc5d400eb434))
* **portal:** add confirm-password field to signup and reset flows ([a644626](https://github.com/syrax90/claude_mobile/commit/a644626913bdcc5c17bac272f2b60432b8a531f9))


### Bug Fixes

* **account-deletion:** resolve 5 reported issues end-to-end ([0775b9d](https://github.com/syrax90/claude_mobile/commit/0775b9d544ea1165d1d4c0c3523c841faf87ba7e))
* **android:** resolve 5 reported issues end-to-end ([1a43c9b](https://github.com/syrax90/claude_mobile/commit/1a43c9becff506141f30eef1fac930a512b0bba7))
* **portal:** keep password eye button on the same row as the input ([5a7f764](https://github.com/syrax90/claude_mobile/commit/5a7f76449873367fd067a62334ca2cfca3d90ca7))
* **portal:** keep password eye button on the same row as the input ([26a5b4a](https://github.com/syrax90/claude_mobile/commit/26a5b4a7b4a538805749d2800cff8ba11f1f3aa1))
* **portal:** restore delete-account Google button and replace password show/hide text with SVG icons ([265f361](https://github.com/syrax90/claude_mobile/commit/265f36117a2da90e8d962b29e886354cf012513b))
* **portal:** restore delete-account Google button and replace password show/hide text with SVG icons ([1b58968](https://github.com/syrax90/claude_mobile/commit/1b58968bb2a601599bcfc2e583d2ffc04213bc5c))
* **portal:** use Google renderButton instead of One Tap for sign-in ([a51a0dc](https://github.com/syrax90/claude_mobile/commit/a51a0dcafa2d3fd55516d166e0ec343f345c0032))
* **portal:** use Google renderButton instead of One Tap for sign-in ([14ba0bc](https://github.com/syrax90/claude_mobile/commit/14ba0bc8ea148f34e4ddecce70fb572996eb0cd4))

## [0.1.7](https://github.com/syrax90/claude_mobile/compare/server-v0.1.6...server-v0.1.7) (2026-05-18)


### Features

* **auth:** add password reset for email-registered users (CLA-55) ([04b5075](https://github.com/syrax90/claude_mobile/commit/04b507576171a178597d0cfc9a263d4a05fee65b))
* **auth:** add password reset for email-registered users (CLA-55) ([b99341c](https://github.com/syrax90/claude_mobile/commit/b99341c8b91220d756a032e434eae2b3bd5a0211))
* **auth:** log out mobile user after admin unregisters them ([8d2ce7b](https://github.com/syrax90/claude_mobile/commit/8d2ce7bbc371b0344c3dc2aee38e58db55854b3f))
* **auth:** log out mobile user after admin unregisters them ([27ae8fa](https://github.com/syrax90/claude_mobile/commit/27ae8fab28c1fab4d402926a92cf3396e14f43f9))
* **central-server:** users-centric admin dashboard refactor (CLA-56) ([9df563b](https://github.com/syrax90/claude_mobile/commit/9df563bd33cfe717b0548c3ae8a6ad7d7b1ca0e2))
* **central-server:** users-centric admin dashboard refactor (CLA-56) ([8b06345](https://github.com/syrax90/claude_mobile/commit/8b063456841226c5cfc6938de355857499a64df7))
* persist and surface agent version in admin dashboard (CLA) ([e7dcbb6](https://github.com/syrax90/claude_mobile/commit/e7dcbb63447429146c82664da19bd21bef808e23))
* persist and surface agent version in admin dashboard (CLA) ([12f909f](https://github.com/syrax90/claude_mobile/commit/12f909facf133cec77cad693f5f87bebf3bbe7f8))


### Bug Fixes

* **central-server:** close unregister-user modal via OOB swap ([7c0172c](https://github.com/syrax90/claude_mobile/commit/7c0172cf0dcb075ee2122f54559786c7209df9d8))
* **central-server:** close unregister-user modal via OOB swap ([e136fc8](https://github.com/syrax90/claude_mobile/commit/e136fc8b293b3a70aff40afd80b112f113db883a))

## [0.1.6](https://github.com/syrax90/claude_mobile/compare/server-v0.1.5...server-v0.1.6) (2026-05-15)


### Bug Fixes

* **agent:** deliver manifest body inline over relay (proto-v2) ([a7ebd08](https://github.com/syrax90/claude_mobile/commit/a7ebd08837774992fb60f28fbe89891ae1408d26))

## [0.1.5](https://github.com/syrax90/claude_mobile/compare/server-v0.1.4...server-v0.1.5) (2026-05-14)


### Bug Fixes

* **agent:** gate mobile "Paired" on agent.online=true; harden silent failure paths ([a863117](https://github.com/syrax90/claude_mobile/commit/a86311778e090c15da3bdbfe3c17bcb8f5c6a634))
* **pairing:** gate mobile "Paired" on agent.online=true; harden silent failure paths ([b45d31a](https://github.com/syrax90/claude_mobile/commit/b45d31aff702acca8fd3d06701af08911930604b))

## [0.1.4](https://github.com/syrax90/claude_mobile/compare/server-v0.1.3...server-v0.1.4) (2026-05-14)


### Bug Fixes

* **agent:** restore agent log observability and close QR-before-WS race ([2d94149](https://github.com/syrax90/claude_mobile/commit/2d9414997294e747d1e30c232830d97d09513108))
* **pairing:** harden agent relay_url comparator (scheme family, default-port normalisation, userinfo/query/fragment rejection) ([4b34cd5](https://github.com/syrax90/claude_mobile/commit/4b34cd5c2f8ec5f1506b314d2fbfab61485a1ca6))
* **pairing:** persist relay_url server-side so dispatch and recovery agree ([4b34cd5](https://github.com/syrax90/claude_mobile/commit/4b34cd5c2f8ec5f1506b314d2fbfab61485a1ca6))
* **pairing:** restore agent log observability and close QR-before-WS race ([4b34cd5](https://github.com/syrax90/claude_mobile/commit/4b34cd5c2f8ec5f1506b314d2fbfab61485a1ca6))

## [0.1.3](https://github.com/syrax90/claude_mobile/compare/server-v0.1.2...server-v0.1.3) (2026-05-13)


### Bug Fixes

* **database:** clear claimed_agent_id FK before deleting agent ([ac416fd](https://github.com/syrax90/claude_mobile/commit/ac416fd8d93b06bc581f65a773db706f3d61f04b))
* **database:** clear claimed_agent_id FK before deleting agent ([9f909ee](https://github.com/syrax90/claude_mobile/commit/9f909ee835bf87782de9c364fdc0f6e6671cd9b9))

## [0.1.2](https://github.com/syrax90/claude_mobile/compare/server-v0.1.1...server-v0.1.2) (2026-05-08)


### Bug Fixes

* **pairing:** resolve offline-after-pairing via agent-derived WS URL and sys.exit restart ([cae3ae2](https://github.com/syrax90/claude_mobile/commit/cae3ae2ad559cb8cbe09b7f2da0305f6fd28e2ff))
* **pairing:** resolve offline-after-pairing via agent-derived WS URL and sys.exit restart ([3b88eb2](https://github.com/syrax90/claude_mobile/commit/3b88eb2464ace3a780c1f195d9b19601ba8fcf6a))

## [0.1.1](https://github.com/syrax90/claude_mobile/compare/server-v0.1.0...server-v0.1.1) (2026-05-08)


### Features

* add non-expiring token support by omitting exp claim when TTL is 0 ([ada6181](https://github.com/syrax90/claude_mobile/commit/ada6181c3f3e8faea842312320e0834fa2ed953d))
* add non-expiring token support by omitting exp claim when TTL is 0 ([649fc89](https://github.com/syrax90/claude_mobile/commit/649fc8903a88bc0069483604936906cb35cd5b07))
* add real-time agent online/offline status via user-scoped WebSocket channel ([3fcd576](https://github.com/syrax90/claude_mobile/commit/3fcd57643b7082d243583161b11157e9bf3c7524))
* add real-time agent online/offline status via user-scoped WebSocket channel ([27b3431](https://github.com/syrax90/claude_mobile/commit/27b34319d403bce8cccee5059f092e5d11035bc4))
* **cla-30:** central server WebSocket relay with agent registration and web dashboard ([6d2762b](https://github.com/syrax90/claude_mobile/commit/6d2762b1d548ac918adac458abff387c43dcd4e4))
* **cla-32:** Android QR pairing and dual-mode connection relay ([066cd00](https://github.com/syrax90/claude_mobile/commit/066cd00b6cae954529e98fc562c1b6ff3b660e78))
* **cla-32:** Android QR pairing and dual-mode connection relay ([a93d4d7](https://github.com/syrax90/claude_mobile/commit/a93d4d7d2456030e811a735730f9f6e420615b75))
* **cla-33:** implement user authentication system with registration, login, and Google OAuth ([d5cbed1](https://github.com/syrax90/claude_mobile/commit/d5cbed193a7f4770cebc876f16d2a2a3ab2ec1d0))
* **cla-33:** implement user authentication system with registration, login, and Google OAuth ([1865ba5](https://github.com/syrax90/claude_mobile/commit/1865ba5d5c375f17a8d0addc5060fbf537635634))
* **cla-34:** implement user-owned agent management with credential isolation ([77135f5](https://github.com/syrax90/claude_mobile/commit/77135f59c652f95a1dcc6c8691db6cc3a4b47a25))
* **cla-34:** implement user-owned agent management with credential isolation ([e26746e](https://github.com/syrax90/claude_mobile/commit/e26746e60cd4ec751fe89ab0d379204020c9d70a))
* **CLA-38:** implement email verification for email/password registr… ([cb4e71b](https://github.com/syrax90/claude_mobile/commit/cb4e71bb0f4eddfdbb6ebc253fe7d148e26f9839))
* **CLA-38:** implement email verification for email/password registration via server OTP ([fa8c2d1](https://github.com/syrax90/claude_mobile/commit/fa8c2d100d02fd174fe5e790e7ce8905c225b538))
* **cla-42:** wire-contract versioning, auto-update, Play publishing, and CI/CD ([204350d](https://github.com/syrax90/claude_mobile/commit/204350dfb2a017a8fbe6b3169a5f225e5f408c76))
* **cla-44:** wire StagedBinaryUpdater, force-update endpoint, launcher rollback, and Android update UX ([4d27647](https://github.com/syrax90/claude_mobile/commit/4d27647f9d93c36ad77c0110094434c450bdc3bf))
* **cla-44:** wire StagedBinaryUpdater, force-update endpoint, launcher rollback, and Android update UX ([e5d4da1](https://github.com/syrax90/claude_mobile/commit/e5d4da1851e9e45f26472515dc166541f505a9ba))
* **CLA-50:** agent-initiated QR pairing across server, agent, and Android ([8d1f9b9](https://github.com/syrax90/claude_mobile/commit/8d1f9b956791d2944c4732af165327e7cd2f78ca))
* enforce admin-users-never-own-agents invariant and fix viewer security gaps ([6280127](https://github.com/syrax90/claude_mobile/commit/62801275d22805a871fa8e349206d27b9372cd71))
* enforce admin-users-never-own-agents invariant and fix viewer security gaps ([4367e5d](https://github.com/syrax90/claude_mobile/commit/4367e5dc2d1705bf9b5eae2887060b49023c945c))
* **mobaide_agent:** agent-initiated QR pairing across server, agent, and Android ([5fa3179](https://github.com/syrax90/claude_mobile/commit/5fa3179286bfc51948c1727cbc3412f4ef042a89))


### Bug Fixes

* **cla-30:** resolve validation warnings — secure cookie, unused var, re-registration race ([37a7045](https://github.com/syrax90/claude_mobile/commit/37a704520cec95026f9e397cc841e5e65725df44))
* fail-closed trust key pinning and fetch-trust-key CLI verb ([2dd5613](https://github.com/syrax90/claude_mobile/commit/2dd561377071f0c6c66f55eb473db58cb716e677))
* fail-closed trust key pinning and fetch-trust-key CLI verb ([4a8f281](https://github.com/syrax90/claude_mobile/commit/4a8f281b397807112dde6ab19b43fa6686d299ed))
* issue dashboard login cookie as session cookie when TTL=0 ([fc619a5](https://github.com/syrax90/claude_mobile/commit/fc619a5fea74c4c2d85ed1d15def6e332e340e26))
* issue dashboard login cookie as session cookie when TTL=0 ([203bcd7](https://github.com/syrax90/claude_mobile/commit/203bcd7f70738456d584ddabadd83ce96a29f7e5))
* recover from server-side JWT invalidation on mobile client ([32b4773](https://github.com/syrax90/claude_mobile/commit/32b4773425ea8ad230094c85f3683f52e71f4918))
* recover from server-side JWT invalidation on mobile client ([389c950](https://github.com/syrax90/claude_mobile/commit/389c95033d59378ff99cec36193a47803480fd3a))
* **relay:** fix session-not-showing and blank-terminal-on-reopen bugs ([e8894ab](https://github.com/syrax90/claude_mobile/commit/e8894ab364cdcb87fe74411bce0e9e4b91c30862))
* **relay:** unstick keyboard on session reopen via explicit mobile_session_attach ([b3c829e](https://github.com/syrax90/claude_mobile/commit/b3c829ee3deb538a7e476e9d101aeee406685b03))
* **relay:** unstick keyboard on session reopen via explicit mobile_session_attach ([45e5731](https://github.com/syrax90/claude_mobile/commit/45e5731766124129afc004075c8c1af140d4eb1f))


### Documentation

* new docs/email-verification-workflow.md; updated deploy/prod/bootstrap-mobaide.md with SMTP guidance. ([fa8c2d1](https://github.com/syrax90/claude_mobile/commit/fa8c2d100d02fd174fe5e790e7ce8905c225b538))

## [Unreleased]

### Breaking
- **`POST /api/pairing/initiate` no longer returns a `ws_url` field.** The
  pairing WS URL is now derived agent-side from `RELAY_SERVER_URL` + the
  response `nonce` (single source of truth). Removes a class of
  deployment-skew bugs where a stale server image returned an `https://`
  scheme that the Python `websockets` client hard-rejected with
  `"isn't a valid URI: scheme isn't ws or wss"`. The
  `derive_ws_url` helper in `central_server.pairing.qr_signer` is removed.

### Added
- **QR pairing endpoints (CLA-50):**
  * ``POST /api/pairing/initiate`` — anonymous; agent posts to receive a
    signed nonce + QR payload (``MOBA1|<nonce>|<ws_url>|<fp>``). Returns
    503 when ``MANIFEST_SIGNING_PRIVATE_KEY`` is unset.
  * ``POST /api/pairing/claim`` — authenticated (mobile user); claims a
    scanned nonce, creates the agent row, and pushes signed credentials
    (``agent_id``/``agent_token``) directly to the waiting agent over
    ``WS /ws/pairing/{nonce}``.
  * ``WS /ws/pairing/{nonce}`` — anonymous, single-flight WebSocket the
    agent holds open while the QR is displayed; closed (with the push
    payload) the instant mobile claims the nonce, or with code 4410
    (gone) if the nonce expires before a claim.
- Schema migration 0005 (``pairing_qr``): adds ``pairing_sessions`` table
  (``nonce``, ``agent_id``, ``owner_user_id``, ``expires_at``,
  ``claimed_at``) used by the QR flow. Pure additive; runs automatically
  on startup.
- ``GET /api/v1/agent/trust_key`` — public, anonymous endpoint that
  exposes ``MANIFEST_SIGNING_PUBLIC_KEY`` so the agent install scripts
  and ``mobaide-agent fetch-trust-key`` can bootstrap
  ``<prefix>/trust/central_server.pub`` without operator-side env-var
  plumbing on each install host. Returns 503 when the env var is
  unset (matches the existing manifest-publish 503 pattern).
- Prompt-templates CRUD: ``GET/POST /api/templates``,
  ``GET/PUT/DELETE /api/templates/{id}``, and
  ``POST /api/templates/{id}/touch`` (updates ``last_used_at`` and bumps the
  template to the top of the recents list).
- ``prompt_templates`` SQLite table (schema v6 migration — pure additive; runs
  automatically on startup alongside the existing v1-v5 migrations). Indexed
  on ``owner_user_id`` for per-user scoped queries.
- Three new push events broadcast over the existing ``/ws/user-events``
  channel: ``template.created``, ``template.updated``, and
  ``template.deleted`` — so all connected clients for a user stay in sync
  without polling.
- ``__version__`` exposed via ``importlib.metadata.version("central-server")``
  and used as the canonical source of truth for ``FastAPI(version=...)`` and
  the relay handshake ``server_version`` field.
- ``[project.scripts]`` entry ``claude-central``.
- ``GET /api/version`` endpoint returning name, server_version,
  protocol_versions, min_client_version, capabilities, and
  latest_agent_version. The manifest body/signature is NOT returned here;
  agents receive it inline over the relay tunnel (proto-v2).
- Manifest store and HTTP routes:
  * ``GET /api/v1/agent/manifest.json`` — public read (404 when no manifest
    has been published yet — install scripts treat 404 as a first-install
    bootstrap).
  * ``POST /api/internal/agent_manifest`` — token-auth via ``X-Release-Token``;
    validates an Ed25519 signature against the configured public key before
    persisting.
- Agent-tunnel handshake validates ``protocol_version`` against
  ``SUPPORTED_PROTOCOL_VERSIONS`` and closes with code ``4002`` when the
  agent is outside the supported range. ``auth_ok`` now carries the signed
  manifest body inline (``manifest_body`` + ``manifest_signature``) — proto-v2
  replaces the earlier URL-pointer design.
- Forward-compat ``unknown_control_type`` counter + WARN logging on
  ``_handle_control_json`` fall-through.
- ``cryptography>=43.0`` runtime dependency for Ed25519 verification.

### Configuration

New environment variables:

* ``RELEASE_AUTH_TOKEN`` — bearer token gating ``POST /api/internal/agent_manifest``.
* ``MANIFEST_SIGNING_PUBLIC_KEY`` — base64-encoded Ed25519 public key used to
  validate manifests posted by the release pipeline.
* ``MANIFEST_STORE_PATH`` — file system path for the persisted manifest
  (default ``data/agent_manifest.json``).
* ``MANIFEST_SIGNING_PRIVATE_KEY`` — base64-encoded Ed25519 private key
  paired with ``MANIFEST_SIGNING_PUBLIC_KEY``. Required for the QR pairing
  flow: the server signs the push payload delivered to the agent over
  ``WS /ws/pairing/{nonce}``. ``POST /api/pairing/initiate`` returns 503
  when unset.
* ``PUBLIC_BASE_URL`` — public HTTPS base URL of this server (e.g.
  ``https://mobaide.com``). Embedded in the QR payload so the agent can
  open the right WebSocket. Falls back to the ``Host`` header of the
  initiate request when unset.
* ``PAIRING_QR_TOKEN_TTL_SECONDS`` — lifetime of a pairing nonce in
  seconds (default ``120``).
