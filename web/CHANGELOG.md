# Changelog

## [0.1.49](https://github.com/syrax90/mobaide/compare/web-v0.1.48...web-v0.1.49) (2027-01-02)


### Features

* **agent,android,ios,web:** rich answers in Cursor, Antigravity, GitHub Copilot, Pi, OpenCode and Junie chats ([#1331](https://github.com/syrax90/mobaide/issues/1331)) ([a77690c](https://github.com/syrax90/mobaide/commit/a77690c98c96288a9905edaeab507c6509dbf028))
* **agent,server,android,ios,web:** accept only enrolled devices over the secure channel by default ([#1242](https://github.com/syrax90/mobaide/issues/1242)) ([#1255](https://github.com/syrax90/mobaide/issues/1255)) ([fb0ea57](https://github.com/syrax90/mobaide/commit/fb0ea574a52fbd37cdbeca5bcb19d0db7630b964))


### Bug Fixes

* **agent:** clear git locks on Windows too, keep branches with one folder name apart ([#1334](https://github.com/syrax90/mobaide/issues/1334)) ([7ea9f33](https://github.com/syrax90/mobaide/commit/7ea9f334eadef9cd6386fe3a3bc1ff7cfd7387ab))
* **android,ios,web:** keep the encryption keys of an account over a sign-out ([#1312](https://github.com/syrax90/mobaide/issues/1312)) ([38e4d96](https://github.com/syrax90/mobaide/commit/38e4d969e9b583a5b2b44abd78b81eab31701ea2))
* **android:** say that the user must cancel a scheduled account deletion ([#1304](https://github.com/syrax90/mobaide/issues/1304)) ([768be64](https://github.com/syrax90/mobaide/commit/768be6451e500f16f8dee9b6460c581b48179de3))
* **web:** copy on non-Latin keyboards, resume live updates after an outage, and open sessions after a release ([#1297](https://github.com/syrax90/mobaide/issues/1297)) ([8f37b7a](https://github.com/syrax90/mobaide/commit/8f37b7ab3e698541d346a94e6cffb425ed626ac7))
* **web:** keep chat menus, the newest lines, unsent drafts and the session list in place ([#1285](https://github.com/syrax90/mobaide/issues/1285)) ([5c23920](https://github.com/syrax90/mobaide/commit/5c2392016affe18b12f5e3e2fb054575acc4fe86))
* **web:** keep the chat at its end when the answer to a card tap comes at once ([#1333](https://github.com/syrax90/mobaide/issues/1333)) ([f8de968](https://github.com/syrax90/mobaide/commit/f8de968588f259365a021e6fc83b845d452879b9))
* **web:** keep the highlighted base branch in view and clear an old launch error in New Session ([#1301](https://github.com/syrax90/mobaide/issues/1301)) ([0e40132](https://github.com/syrax90/mobaide/commit/0e401323d942708c692f6be930ef64e452349f43))

## [0.1.48](https://github.com/syrax90/mobaide/compare/web-v0.1.47...web-v0.1.48) (2026-12-31)


### Features

* **agent,android,ios,web:** add a Copilot Fusion tier choice to GitHub Copilot sessions ([#1202](https://github.com/syrax90/mobaide/issues/1202)) ([#1263](https://github.com/syrax90/mobaide/issues/1263)) ([9caa3df](https://github.com/syrax90/mobaide/commit/9caa3df726c9ee795bcd40753e9cd46cb74440d7))
* **agent,android,ios,web:** reopen open chats after an agent restart ([#1040](https://github.com/syrax90/mobaide/issues/1040)) ([#1265](https://github.com/syrax90/mobaide/issues/1265)) ([d6f5f68](https://github.com/syrax90/mobaide/commit/d6f5f68e83e86c7783954cbac991c8d576382bce))
* **agent,android,ios,web:** show Claude and Codex plan usage in chat ([#1197](https://github.com/syrax90/mobaide/issues/1197)) ([#1264](https://github.com/syrax90/mobaide/issues/1264)) ([e92f3ba](https://github.com/syrax90/mobaide/commit/e92f3ba3e84d31bee8347d004abb224d2df79d5a))
* **agent,server,android,ios,web:** add rich-answer cards to Claude and Codex chat answers ([#1150](https://github.com/syrax90/mobaide/issues/1150)) ([#1272](https://github.com/syrax90/mobaide/issues/1272)) ([111d3c8](https://github.com/syrax90/mobaide/commit/111d3c87890cf5d3cfd200e5ac4b7ab698cdd004))
* **agent,server,web:** add GitHub Copilot and Radius sign-in to Pi chats ([#1262](https://github.com/syrax90/mobaide/issues/1262)) ([9f52246](https://github.com/syrax90/mobaide/commit/9f52246909e04048aa7028015130366ac61b167c))
* **android,ios,web:** green usage bars on mobile and an icon for Rich answers ([#1307](https://github.com/syrax90/mobaide/issues/1307)) ([0668121](https://github.com/syrax90/mobaide/commit/0668121b3ce92469da48af7074474af3bf7cdaf5))

## [0.1.47](https://github.com/syrax90/mobaide/compare/web-v0.1.46...web-v0.1.47) (2026-12-24)


### Features

* **agent,server,android,ios,web:** allow dev-server previews on a strict computer with the user's consent ([#1252](https://github.com/syrax90/mobaide/issues/1252)) ([#1256](https://github.com/syrax90/mobaide/issues/1256)) ([ac435be](https://github.com/syrax90/mobaide/commit/ac435beb759badfd07a038545e676f979de737ca))
* **agent,server,android,ios,web:** preview the computer's dev server through the relay ([#1041](https://github.com/syrax90/mobaide/issues/1041)) ([#1149](https://github.com/syrax90/mobaide/issues/1149)) ([c4f0f7e](https://github.com/syrax90/mobaide/commit/c4f0f7e9601dbf04b8a4a7e00ffccc61fc9eff03))
* **android,ios,web:** stop open previews from the agent settings ([#1253](https://github.com/syrax90/mobaide/issues/1253)) ([7f600b0](https://github.com/syrax90/mobaide/commit/7f600b0aba75d52675e21f275f8987c7943536c1))


### Bug Fixes

* **agent,android,ios,web:** say that devices add needs administrator on Windows ([#1258](https://github.com/syrax90/mobaide/issues/1258)) ([830ee70](https://github.com/syrax90/mobaide/commit/830ee7070aed7b4cc368bf6f1e28d52a158989ff))

## [0.1.46](https://github.com/syrax90/mobaide/compare/web-v0.1.45...web-v0.1.46) (2026-12-22)


### Features

* **agent,android,ios,web:** add a Refresh button to the base branch picker ([#1193](https://github.com/syrax90/mobaide/issues/1193)) ([b858a8a](https://github.com/syrax90/mobaide/commit/b858a8a3e8a20f54d0a7484f6e515a3df21b137e))
* **agent,server,android,ios,web:** run Claude Code Mode in chat sessions ([#1192](https://github.com/syrax90/mobaide/issues/1192)) ([4908b58](https://github.com/syrax90/mobaide/commit/4908b58ba5d4f48334c37a04e78287b44a6cf8be))


### Bug Fixes

* **web:** keep a pairing link through sign-up, cancel a left pairing code, retry a failed token mint ([#1181](https://github.com/syrax90/mobaide/issues/1181)) ([144df80](https://github.com/syrax90/mobaide/commit/144df8069b707888e630b6ab27beaabeef0abd11))
* **web:** keep typing focus after terminal buttons, ignore IME Enter in chat, and memoize the open diff ([#1187](https://github.com/syrax90/mobaide/issues/1187)) ([2748072](https://github.com/syrax90/mobaide/commit/274807203c8152c9f90b14882f003f0c3bce5655))

## [0.1.45](https://github.com/syrax90/mobaide/compare/web-v0.1.44...web-v0.1.45) (2026-12-19)


### Features

* **agent,server,android,ios,web:** run OpenCode voice cleanup on the default provider's small model ([#1142](https://github.com/syrax90/mobaide/issues/1142)) ([8f2f28d](https://github.com/syrax90/mobaide/commit/8f2f28dc46aab5758469ef3d37fe8878e8377155))
* **server,android,ios,web:** warn about Antigravity terms in the voice-cleanup notice ([#1140](https://github.com/syrax90/mobaide/issues/1140)) ([76a240e](https://github.com/syrax90/mobaide/commit/76a240ec1875a3466c55a55b26763ba86bf425c2))


### Bug Fixes

* **android:** stop the Auto Scan detail replaying its log on reconnect and keep the log following ([#1159](https://github.com/syrax90/mobaide/issues/1159)) ([6df9b0d](https://github.com/syrax90/mobaide/commit/6df9b0d50adc43df2f2d5a8db72e9a1d32122268))
* **web:** bound the agent-token mint so a stalled request cannot block a computer ([#1173](https://github.com/syrax90/mobaide/issues/1173)) ([5897445](https://github.com/syrax90/mobaide/commit/58974451f7c2e79395677982d1cadd9c0485c079))
* **web:** close connecting WebSockets on pagehide so a cached page cannot block the next one ([#1190](https://github.com/syrax90/mobaide/issues/1190)) ([7fdfb51](https://github.com/syrax90/mobaide/commit/7fdfb51c0d57392f3c02e5e26fa88be473e18318))
* **web:** give a re-armed agent channel a fresh token-mint budget ([#1171](https://github.com/syrax90/mobaide/issues/1171)) ([4409990](https://github.com/syrax90/mobaide/commit/44099906595574f381ec56c32e47ae61d4fd44b4))
* **web:** keep the sessions panel's scroll position when switching sessions ([#1146](https://github.com/syrax90/mobaide/issues/1146)) ([f8b62f0](https://github.com/syrax90/mobaide/commit/f8b62f0a362b429a89424818eb7ffc7e1715ae77))
* **web:** keep the workspace editor open on its own rename and hide every in-flight workspace delete ([#1172](https://github.com/syrax90/mobaide/issues/1172)) ([91c649c](https://github.com/syrax90/mobaide/commit/91c649cbf32aa5df367bd658c546679d08dea942))
* **web:** release ended terminals and keep immersive mode across session switches ([#1164](https://github.com/syrax90/mobaide/issues/1164)) ([59c3011](https://github.com/syrax90/mobaide/commit/59c3011a5a1fedf153efbf80ba2d551db0b4b87a))
* **web:** restart the Auto Scan detail when a snapshot lists a new run ([#1184](https://github.com/syrax90/mobaide/issues/1184)) ([97f6eca](https://github.com/syrax90/mobaide/commit/97f6eca2537f354ad34ee1dc361d07d864f3c8a7))

## [0.1.44](https://github.com/syrax90/mobaide/compare/web-v0.1.43...web-v0.1.44) (2026-12-14)


### Features

* **agent,server,android,ios,web:** dismiss another computer's alert when its attention clears ([#1092](https://github.com/syrax90/mobaide/issues/1092)) ([#1133](https://github.com/syrax90/mobaide/issues/1133)) ([947cc19](https://github.com/syrax90/mobaide/commit/947cc19d89d22a1f6be42c2adf7c7e32b3678d3d))
* **agent,server,android,ios,web:** secure channel device approval, approval tickets and strict mode (E2E Stages 3-4) ([#1136](https://github.com/syrax90/mobaide/issues/1136)) ([2cf618f](https://github.com/syrax90/mobaide/commit/2cf618f8d311d31078f6812e1eb35085a450bfa4))


### Bug Fixes

* **agent,web,android,ios:** group Auto Scan worktree sessions under their workspace ([#1132](https://github.com/syrax90/mobaide/issues/1132)) ([7af4ade](https://github.com/syrax90/mobaide/commit/7af4adeee86db5063c6e916b00487cc5fc33742b))

## [0.1.43](https://github.com/syrax90/mobaide/compare/web-v0.1.42...web-v0.1.43) (2026-12-14)


### Features

* **server,web,android,ios:** fold idle workspaces and drag-reorder the sessions tree ([#1128](https://github.com/syrax90/mobaide/issues/1128)) ([ba8ecef](https://github.com/syrax90/mobaide/commit/ba8ecef7a7b965786bc16a6bb17a3bdbe9c325f4))
* **web,ios:** show the reorder arrows icon on the sessions list ([#1129](https://github.com/syrax90/mobaide/issues/1129)) ([bf4d1e3](https://github.com/syrax90/mobaide/commit/bf4d1e30494e3cc27b91433d2fd1443cf108120d))
* **web:** group the sessions panel as agent → workspace → session ([#1109](https://github.com/syrax90/mobaide/issues/1109)) ([d0d3315](https://github.com/syrax90/mobaide/commit/d0d3315b4d2120529f8f52e0b65034e11f7ea584))

## [0.1.42](https://github.com/syrax90/mobaide/compare/web-v0.1.41...web-v0.1.42) (2026-12-11)


### Features

* **agent,android,ios,web:** show OpenCode's model-retry wait in the chat status line ([#1079](https://github.com/syrax90/mobaide/issues/1079)) ([#1085](https://github.com/syrax90/mobaide/issues/1085)) ([048323e](https://github.com/syrax90/mobaide/commit/048323e068e4192003039f713328bd18054153c5))


### Bug Fixes

* **agent,server,android,ios,web:** pick a listed Gemini Low model for Antigravity voice cleanup ([#1074](https://github.com/syrax90/mobaide/issues/1074)) ([#1081](https://github.com/syrax90/mobaide/issues/1081)) ([8426b1d](https://github.com/syrax90/mobaide/commit/8426b1d9f9db3462942c405f3ed3f69424550840))
* **ios,web:** fail WebSockets that do not connect within 30 s ([#1076](https://github.com/syrax90/mobaide/issues/1076)) ([#1095](https://github.com/syrax90/mobaide/issues/1095)) ([ffcbbea](https://github.com/syrax90/mobaide/commit/ffcbbeacbb043154a26a9dc0273cb2735614f9f4))

## [0.1.41](https://github.com/syrax90/mobaide/compare/web-v0.1.40...web-v0.1.41) (2026-12-06)


### Features

* **agent,android,ios,web:** optional Gemini API key for Antigravity ([#1043](https://github.com/syrax90/mobaide/issues/1043)) ([#1065](https://github.com/syrax90/mobaide/issues/1065)) ([3ad1b4a](https://github.com/syrax90/mobaide/commit/3ad1b4a3b6d4cb3f727bd7ee84bb473a8175e061))


### Bug Fixes

* **web:** give "Secure this computer" its own page mode ([#1066](https://github.com/syrax90/mobaide/issues/1066)) ([4c39c86](https://github.com/syrax90/mobaide/commit/4c39c86289054c6fa8308b24f7db9302cf8f099f))

## [0.1.40](https://github.com/syrax90/mobaide/compare/web-v0.1.39...web-v0.1.40) (2026-12-05)


### Features

* **agent,web:** show pairing code version 2 by default (E2E step 2E) ([#1061](https://github.com/syrax90/mobaide/issues/1061)) ([5c42ab7](https://github.com/syrax90/mobaide/commit/5c42ab70279140210c04aebfe04ddd0206bc0e6b))

## [0.1.39](https://github.com/syrax90/mobaide/compare/web-v0.1.38...web-v0.1.39) (2026-12-05)


### Features

* **android,ios,web:** collapse the key fingerprint of an encrypted computer ([#1049](https://github.com/syrax90/mobaide/issues/1049)) ([10d5ee8](https://github.com/syrax90/mobaide/commit/10d5ee8c8ca1fc7a43f984dd284dc8a291a4795a))


### Bug Fixes

* **agent:** refresh the CLI model lists every 5 minutes ([#1035](https://github.com/syrax90/mobaide/issues/1035)) ([23d754b](https://github.com/syrax90/mobaide/commit/23d754b84803f5a2a7464df9b6adc629ff4c5032))
* **android,web:** draw a clearly open lock for unencrypted computers ([#1060](https://github.com/syrax90/mobaide/issues/1060)) ([5fa5bf7](https://github.com/syrax90/mobaide/commit/5fa5bf705fdad4812a7698bb4b9db5186869988f))
* **android:** read 24-bit and 256-color SGR correctly in Auto Scan log ([#1036](https://github.com/syrax90/mobaide/issues/1036)) ([ddfd223](https://github.com/syrax90/mobaide/commit/ddfd223fcd0b4ba539263cc5b6fc0695b4647c54))
* **server,android,ios,web:** show the encryption state right after pairing ([#1059](https://github.com/syrax90/mobaide/issues/1059)) ([a2b9173](https://github.com/syrax90/mobaide/commit/a2b91738d68dc592e43d3c31edca54b1826f9983))

## [0.1.38](https://github.com/syrax90/mobaide/compare/web-v0.1.37...web-v0.1.38) (2026-12-04)


### Features

* **agent,server,android,ios,web:** add the secure channel and turn it on in compatible mode (proto-v8) ([#1046](https://github.com/syrax90/mobaide/issues/1046)) ([c18e263](https://github.com/syrax90/mobaide/commit/c18e26331677828b57538a8e43524fdbfad950b2))

## [0.1.37](https://github.com/syrax90/mobaide/compare/web-v0.1.36...web-v0.1.37) (2026-11-30)


### Features

* **agent,android,ios,web:** add a Copilot sandbox switch for shell commands ([#942](https://github.com/syrax90/mobaide/issues/942)) ([384b0c4](https://github.com/syrax90/mobaide/commit/384b0c4d88a23534e076c727bf09bb8e66d2ed9b))


### Bug Fixes

* **server,web:** close a session socket whose send stalls ([#1022](https://github.com/syrax90/mobaide/issues/1022)) ([7733c7b](https://github.com/syrax90/mobaide/commit/7733c7b51b573357df21cddaeb922d1a347ee80b))

## [0.1.36](https://github.com/syrax90/mobaide/compare/web-v0.1.35...web-v0.1.36) (2026-11-28)


### Features

* **agent,android,ios,web:** add @ file mentions to the chat composer ([#1002](https://github.com/syrax90/mobaide/issues/1002)) ([434048d](https://github.com/syrax90/mobaide/commit/434048d4fee92d5d0d0058a81ede76eb6d15af10))
* **agent,android,ios,web:** fork a chat from a chosen answer ([#1001](https://github.com/syrax90/mobaide/issues/1001)) ([18ab4ba](https://github.com/syrax90/mobaide/commit/18ab4bafe97f6d9a0604f6466e36b4893c577b75))
* **agent,server,android,ios,web:** answer chat permission requests from the notification ([#1000](https://github.com/syrax90/mobaide/issues/1000)) ([c4ac9ee](https://github.com/syrax90/mobaide/commit/c4ac9eee8c7f4e81a9db2d16ffb937e44c01f842))
* **web:** show a branch icon on the Fork from here button ([#1009](https://github.com/syrax90/mobaide/issues/1009)) ([4a0d2f8](https://github.com/syrax90/mobaide/commit/4a0d2f8975ca9fe57fe972868294a8801cad4795))

## [0.1.35](https://github.com/syrax90/mobaide/compare/web-v0.1.34...web-v0.1.35) (2026-11-27)


### Features

* **agent,android,ios,web:** offer Claude's predicted next prompt as a tap-to-fill chip ([#991](https://github.com/syrax90/mobaide/issues/991)) ([9fdd560](https://github.com/syrax90/mobaide/commit/9fdd5602c0c95a74b904a42b63bff62b953a78d2))
* **agent,server,android,ios:** harden the agent update trust chain ([#996](https://github.com/syrax90/mobaide/issues/996)) ([07ffd63](https://github.com/syrax90/mobaide/commit/07ffd633bb54b79a1db62f90683eb662d245d7f0))

## [0.1.34](https://github.com/syrax90/mobaide/compare/web-v0.1.33...web-v0.1.34) (2026-11-25)


### Features

* **agent,android,ios,web:** offer Codex Auto review as a launch choice ([#983](https://github.com/syrax90/mobaide/issues/983)) ([035ace9](https://github.com/syrax90/mobaide/commit/035ace9c934b03028284d102510cf9ed430cdb2d))
* **agent,android,ios,web:** show Claude, Codex and Cursor subagents as cards in chat ([#985](https://github.com/syrax90/mobaide/issues/985)) ([0e31007](https://github.com/syrax90/mobaide/commit/0e310072b5a55562fd158459cf98f662ff3aac53))

## [0.1.33](https://github.com/syrax90/mobaide/compare/web-v0.1.32...web-v0.1.33) (2026-11-25)


### Features

* **agent,android,ios,web:** keep the computer awake ([#957](https://github.com/syrax90/mobaide/issues/957)) ([83a6d10](https://github.com/syrax90/mobaide/commit/83a6d10d73d3dc318273c6eff3e0a61bf2a62ca1))


### Bug Fixes

* **agent,android,ios,web:** make the No memory toggle turn off Claude Code auto memory ([#978](https://github.com/syrax90/mobaide/issues/978)) ([0d7f422](https://github.com/syrax90/mobaide/commit/0d7f4226cd42fc4412550a31a65621e73c943303))
* **agent,android,ios,web:** show the next scan time on the Auto Scan detail screen ([#956](https://github.com/syrax90/mobaide/issues/956)) ([11fa545](https://github.com/syrax90/mobaide/commit/11fa54591869b3946d649f2d5aa2f5b7d160f7cc))

## [0.1.32](https://github.com/syrax90/mobaide/compare/web-v0.1.31...web-v0.1.32) (2026-11-23)


### Features

* **server,android,ios,web:** drop the daily limits of cloud voice input ([#950](https://github.com/syrax90/mobaide/issues/950)) ([c94e4ad](https://github.com/syrax90/mobaide/commit/c94e4ad45c811b2d3d40b95cf6cc54c16c4e7072))

## [0.1.31](https://github.com/syrax90/mobaide/compare/web-v0.1.30...web-v0.1.31) (2026-11-23)


### Features

* **server,android,ios,web:** add cloud voice input (Mobaide Cloud) ([#948](https://github.com/syrax90/mobaide/issues/948)) ([2bdaa26](https://github.com/syrax90/mobaide/commit/2bdaa26a96932689ddcc38e11f26a8aa218b1fde))

## [0.1.30](https://github.com/syrax90/mobaide/compare/web-v0.1.29...web-v0.1.30) (2026-11-22)


### Features

* **agent,android,ios,web:** add API key sign-in for Pi providers ([#944](https://github.com/syrax90/mobaide/issues/944)) ([1377f4a](https://github.com/syrax90/mobaide/commit/1377f4a425690b1f32777c26b2cd7177653570fe))
* **agent,android,ios,web:** continue a Claude chat automatically when the usage limit resets ([#938](https://github.com/syrax90/mobaide/issues/938)) ([bcf8f36](https://github.com/syrax90/mobaide/commit/bcf8f36d07378e44eb0e88ece8553ce2880d7041))
* **agent,android,ios,web:** delete sessions from the Continue a session list ([#943](https://github.com/syrax90/mobaide/issues/943)) ([6b4a0a1](https://github.com/syrax90/mobaide/commit/6b4a0a1aff07eaf18b8c39a55fcb423221eb810a))
* **agent,android,ios,web:** follow background work in OpenCode, Copilot and Antigravity chats ([#936](https://github.com/syrax90/mobaide/issues/936)) ([9ce7e71](https://github.com/syrax90/mobaide/commit/9ce7e712cb1cb74631eb6394930b543d144b8a97))

## [0.1.29](https://github.com/syrax90/mobaide/compare/web-v0.1.28...web-v0.1.29) (2026-11-20)


### Features

* **agent,android,ios,web:** include Code Mode in Auto Scan ([#925](https://github.com/syrax90/mobaide/issues/925)) ([c54a267](https://github.com/syrax90/mobaide/commit/c54a267b9037650478a92c7ac42371c738d16ba9))


### Bug Fixes

* **agent,android,ios,web:** offer Debug logging in the Claude Code chat view ([#933](https://github.com/syrax90/mobaide/issues/933)) ([213af24](https://github.com/syrax90/mobaide/commit/213af2452bbe458eb34aa67b0cc8dc2a5cd4d81b))
* **agent,android,ios,web:** remap the retired Codex untrusted approval to on-request ([#928](https://github.com/syrax90/mobaide/issues/928)) ([eafdc4a](https://github.com/syrax90/mobaide/commit/eafdc4afd7cad2e8c1631d49e0cdf1d3b3886829))
* **agent,android,ios,web:** send the chosen effort with Ultracode on ([#927](https://github.com/syrax90/mobaide/issues/927)) ([ab6870f](https://github.com/syrax90/mobaide/commit/ab6870ff153ae80a62abc2a64c33cce837760f0a))
* **agent:** count the issues an Auto Scan has taken in "Processed" ([#932](https://github.com/syrax90/mobaide/issues/932)) ([54a03cd](https://github.com/syrax90/mobaide/commit/54a03cd10133a19dc8d3dcca60a9061ca02cef83))
* **android,ios,web:** let Chat be chosen with Claude Code Mode on ([#931](https://github.com/syrax90/mobaide/issues/931)) ([96e4c53](https://github.com/syrax90/mobaide/commit/96e4c5330e38cd5292c2009400c1d6e4d5f550a9))

## [0.1.28](https://github.com/syrax90/mobaide/compare/web-v0.1.27...web-v0.1.28) (2026-11-20)


### Features

* **agent,android,ios,web:** offer to remove the worktree when a session stops ([#915](https://github.com/syrax90/mobaide/issues/915)) ([17a24c5](https://github.com/syrax90/mobaide/commit/17a24c553a9a9cec3720207fd4251364b8fad40d))
* **agent,android,ios,web:** scan GitHub issues and run any agent in Auto Scan ([#914](https://github.com/syrax90/mobaide/issues/914)) ([2ac31b0](https://github.com/syrax90/mobaide/commit/2ac31b0d55b0bb2ce803809c387088ca505930d2))
* **agent,android,ios,web:** support Code Mode for Claude Code, Pi and OpenCode ([#919](https://github.com/syrax90/mobaide/issues/919)) ([4e7326f](https://github.com/syrax90/mobaide/commit/4e7326f867131cb17edd0dd11c8e2d2436b7f60c))

## [0.1.27](https://github.com/syrax90/mobaide/compare/web-v0.1.26...web-v0.1.27) (2026-11-18)


### Features

* **agent,android,ios,web:** add "New conversation" to ACP chat sessions ([#891](https://github.com/syrax90/mobaide/issues/891)) ([42dd11b](https://github.com/syrax90/mobaide/commit/42dd11bb95d62bf7fea86eea5da366aeda498009))


### Bug Fixes

* **agent,android,ios,web:** delete worktrees and branches in background jobs ([#910](https://github.com/syrax90/mobaide/issues/910)) ([056c4aa](https://github.com/syrax90/mobaide/commit/056c4aab855ef6d7a32e0e091f8832f1fcdca5c7))
* **android,ios,web:** ask before a new conversation only when work is lost ([#911](https://github.com/syrax90/mobaide/issues/911)) ([f22a01c](https://github.com/syrax90/mobaide/commit/f22a01c263252db4870660e00afcaad2a3233db9))

## [0.1.26](https://github.com/syrax90/mobaide/compare/web-v0.1.25...web-v0.1.26) (2026-11-17)


### Features

* **agent,server,android,ios,web:** support Junie CLI as a managed agent ([#890](https://github.com/syrax90/mobaide/issues/890)) ([ab85eda](https://github.com/syrax90/mobaide/commit/ab85eda88db22fc10947cd1d6b99287e5c785ae0))


### Bug Fixes

* **agent,android,ios,web:** show background work in the chat header instead of "Ready" ([#887](https://github.com/syrax90/mobaide/issues/887)) ([4a221f7](https://github.com/syrax90/mobaide/commit/4a221f7eb6a70460f7e8a26846fa0484bb59e223))
* **android,ios,web:** rename "ACP session ID" to "Session ID" in session info ([#882](https://github.com/syrax90/mobaide/issues/882)) ([355379b](https://github.com/syrax90/mobaide/commit/355379b691e44162e066af6a914b0d9b0247fbe3))

## [0.1.25](https://github.com/syrax90/mobaide/compare/web-v0.1.24...web-v0.1.25) (2026-11-14)


### Features

* **agent,server,android,ios,web:** support Cursor CLI as a managed agent ([#878](https://github.com/syrax90/mobaide/issues/878)) ([5f6675a](https://github.com/syrax90/mobaide/commit/5f6675aa4a00b33540af54d8923524b7714be9ff))
* **agent,server,android,ios,web:** support GitHub Copilot CLI as a managed agent ([#870](https://github.com/syrax90/mobaide/issues/870)) ([bc37af4](https://github.com/syrax90/mobaide/commit/bc37af4e994114a10ce981338e208af92f94d5b9))
* **agent,server,android,ios,web:** support OpenCode sessions in the chat and the terminal ([#868](https://github.com/syrax90/mobaide/issues/868)) ([8ddd476](https://github.com/syrax90/mobaide/commit/8ddd4766010575519f134a8ed94457ce67776609))
* **agent,server,android,ios,web:** support Pi as a managed agent ([#879](https://github.com/syrax90/mobaide/issues/879)) ([fd738e2](https://github.com/syrax90/mobaide/commit/fd738e2c9866fdf9d436a17c6ade3eb84554eb43))


### Bug Fixes

* **agent,android,ios,web:** stop showing Ready while a Claude Code session still runs ([#875](https://github.com/syrax90/mobaide/issues/875)) ([26b20ec](https://github.com/syrax90/mobaide/commit/26b20ec30d327c9b7e1f3b4b44eca5b22c96448d))

## [0.1.24](https://github.com/syrax90/mobaide/compare/web-v0.1.23...web-v0.1.24) (2026-11-11)


### Features

* **agent,android,ios,web:** sign in to Claude Code, Codex and Antigravity from the chat ([#866](https://github.com/syrax90/mobaide/issues/866)) ([8d5dec9](https://github.com/syrax90/mobaide/commit/8d5dec93dfc6f48245d0daf93328195ec360152f))

## [0.1.23](https://github.com/syrax90/mobaide/compare/web-v0.1.22...web-v0.1.23) (2026-11-11)


### Features

* **agent,android,ios,web:** show which sessions are working and fix missing Ready alerts ([#862](https://github.com/syrax90/mobaide/issues/862)) ([a000817](https://github.com/syrax90/mobaide/commit/a0008176762dd06595f03bacd92936670b32dc09))
* **agent,server,android,ios,web:** notifications for Codex, Antigravity, Terminal sessions and failed turns ([#858](https://github.com/syrax90/mobaide/issues/858)) ([f22e0be](https://github.com/syrax90/mobaide/commit/f22e0bee88f2d989f962bb36c41f0f55dc9f8831))


### Bug Fixes

* **agent,web,android,ios:** keep older messages in long ACP chats ([#859](https://github.com/syrax90/mobaide/issues/859)) ([fa672bb](https://github.com/syrax90/mobaide/commit/fa672bb16c20ee2848cce290e322fa88e9a07a41))

## [0.1.22](https://github.com/syrax90/mobaide/compare/web-v0.1.21...web-v0.1.22) (2026-11-10)


### Features

* **android,ios,web:** remove the external-sessions notice ([#855](https://github.com/syrax90/mobaide/issues/855)) ([d947831](https://github.com/syrax90/mobaide/commit/d94783134bfec76bb5ee32ffd0c7a7418d4d8911))

## [0.1.21](https://github.com/syrax90/mobaide/compare/web-v0.1.20...web-v0.1.21) (2026-11-10)


### Features

* **agent,web,android,ios:** ACP chat sessions for Claude Code and Antigravity ([#849](https://github.com/syrax90/mobaide/issues/849)) ([535ada1](https://github.com/syrax90/mobaide/commit/535ada1555cd5e187122a27acb9038327b46d98a))

## [0.1.20](https://github.com/syrax90/mobaide/compare/web-v0.1.19...web-v0.1.20) (2026-11-09)


### Features

* choose the base branch of a new session's worktree ([#845](https://github.com/syrax90/mobaide/issues/845)) ([ac39a0a](https://github.com/syrax90/mobaide/commit/ac39a0a38e4457945adb7e4a524a540e5abbf11a))
* **web:** add a Sessions tab to the top bar ([#841](https://github.com/syrax90/mobaide/issues/841)) ([672d03b](https://github.com/syrax90/mobaide/commit/672d03b752f4a9c8d3b52451b7dca43a106e0a85))

## [0.1.19](https://github.com/syrax90/mobaide/compare/web-v0.1.18...web-v0.1.19) (2026-11-08)


### Bug Fixes

* **web:** always send force on git branch create and checkout ([#838](https://github.com/syrax90/mobaide/issues/838)) ([bbd2301](https://github.com/syrax90/mobaide/commit/bbd230138349b98d1075946aeb318ff870228be5))

## [0.1.18](https://github.com/syrax90/mobaide/compare/web-v0.1.17...web-v0.1.18) (2026-11-08)


### Features

* **agent,web,android,ios,server:** AI cleanup of dictated text ([#835](https://github.com/syrax90/mobaide/issues/835)) ([596856d](https://github.com/syrax90/mobaide/commit/596856d50924c51145047a58f6e2f97e3d3a2306))
* **git:** allow checkout while sessions use the project folder ([#828](https://github.com/syrax90/mobaide/issues/828)) ([b9311a6](https://github.com/syrax90/mobaide/commit/b9311a6d8bd1eb266856f4b5999b0809fc2b77a1))

## [0.1.17](https://github.com/syrax90/claude_mobile/compare/web-v0.1.16...web-v0.1.17) (2026-11-05)


### Bug Fixes

* **server:** throttle password sign-in and require 8+ char passwords ([c40f660](https://github.com/syrax90/claude_mobile/commit/c40f6604595d8063a1b13da2a9410ceac3941c59))
* **server:** throttle password sign-in and require 8+ char passwords ([03773e0](https://github.com/syrax90/claude_mobile/commit/03773e0b42f4ad7044fdcc278efec169682f4268))
* **server:** validate register email and rate limit verification mail ([4f79a5c](https://github.com/syrax90/claude_mobile/commit/4f79a5c5f152c3eea19c63ce11d207ea303c938b))
* **server:** validate register email and rate limit verification mail ([b9eee0b](https://github.com/syrax90/claude_mobile/commit/b9eee0b41298a8359e7f07978ba21eb5ef02af4d))

## [0.1.16](https://github.com/syrax90/claude_mobile/compare/web-v0.1.15...web-v0.1.16) (2026-11-04)


### Features

* drag-to-reorder projects and agents in the new-session wizard ([5ef2a0f](https://github.com/syrax90/claude_mobile/commit/5ef2a0ffa5d135fe81819bf53c04186aaab6118f))
* drag-to-reorder projects and agents in the new-session wizard ([2182e09](https://github.com/syrax90/claude_mobile/commit/2182e0917636f9d520a33fe3d84b2c41fc8f0b03))


### Bug Fixes

* keep reorder saves on their own agent and account, in drop order ([3ac1b31](https://github.com/syrax90/claude_mobile/commit/3ac1b316dfb1d9c17a664c189a087086ebe71cf5))

## [0.1.15](https://github.com/syrax90/claude_mobile/compare/web-v0.1.14...web-v0.1.15) (2026-10-30)


### Bug Fixes

* say a device revoke signs the device out right away ([f384175](https://github.com/syrax90/claude_mobile/commit/f384175a8902544fc8b959dd23939193c34c2ddd))
* **server,android,ios,web:** let abandoned unverified signups register again ([a1f3f94](https://github.com/syrax90/claude_mobile/commit/a1f3f9425134f4e474fb5aa7bc9aa8a7da2762c7))
* **server,android,ios,web:** let abandoned unverified signups register again ([223ba7f](https://github.com/syrax90/claude_mobile/commit/223ba7f11d276469fa4d88ea45d65d2a51df4432))
* **server:** give mobile and dashboard tokens finite default lifetimes ([5d871e6](https://github.com/syrax90/claude_mobile/commit/5d871e6e898c4bcadaa33eda63a89f3da68883b9))
* **server:** give mobile and dashboard tokens finite default lifetimes ([ed2a141](https://github.com/syrax90/claude_mobile/commit/ed2a1415c068a76261a5e5685a542b022674e220))
* **server:** make device revoke stop already-issued tokens ([18fa46e](https://github.com/syrax90/claude_mobile/commit/18fa46e108204db7903cea9eecfa3943169acdf1))
* **server:** make device revoke stop already-issued tokens ([746321a](https://github.com/syrax90/claude_mobile/commit/746321a712439ced89dde62682c61ceff721b1cb))
* **voice:** keep the screen awake during dictation ([f428bdc](https://github.com/syrax90/claude_mobile/commit/f428bdc8b533c5969f464b46d3fb12d98e8cc34d))
* **voice:** keep the screen awake during dictation ([e63c548](https://github.com/syrax90/claude_mobile/commit/e63c548d1ed18927ebb77486a65995d1b313b6e5))
* **web:** keep the device id bound to the restored session ([c3e7c8e](https://github.com/syrax90/claude_mobile/commit/c3e7c8edec104166ab489c0d1d5f3641ec2b241a))
* **web:** keep the terminal at viewport height with a pinned sessions panel ([c8deecf](https://github.com/syrax90/claude_mobile/commit/c8deecfbdbbaeec047b7f489f90126b1cb944d63))
* **web:** keep the terminal at viewport height with a pinned sessions panel ([68a7126](https://github.com/syrax90/claude_mobile/commit/68a712673d8582bb5ad1631214e0193fc98e2406))

## [0.1.14](https://github.com/syrax90/claude_mobile/compare/web-v0.1.13...web-v0.1.14) (2026-10-26)


### Features

* **android,ios,web:** animate the hand-off to the nearest session after stopping the current one ([66942ef](https://github.com/syrax90/claude_mobile/commit/66942ef836df00c70591008a5fc0dc347ab1f822))
* **android,ios,web:** animate the hand-off to the nearest session after stopping the current one ([d785cd5](https://github.com/syrax90/claude_mobile/commit/d785cd51be37b71604a1c24f0325e2f7c8e79394))
* **android,ios,web:** move to the nearest open session after stopping the current one ([19f707e](https://github.com/syrax90/claude_mobile/commit/19f707ed52e4b6f79b38084baf1476b6f43d72ca))
* **android,ios,web:** move to the nearest open session after stopping the current one ([c56f442](https://github.com/syrax90/claude_mobile/commit/c56f442ba532f5a6d778d1ee1c8f0f5cc8fdc39d))

## [0.1.13](https://github.com/syrax90/claude_mobile/compare/web-v0.1.12...web-v0.1.13) (2026-10-23)


### Features

* opt-in on-PC voice input in the agent and Android, iOS and web clients ([#736](https://github.com/syrax90/claude_mobile/issues/736), [#737](https://github.com/syrax90/claude_mobile/issues/737)) ([7fb5482](https://github.com/syrax90/claude_mobile/commit/7fb5482a39eb2a7d4fd33e84c05e3237f23ec175))
* **sessions:** stop sessions from the terminal sessions panel ([943d12d](https://github.com/syrax90/claude_mobile/commit/943d12de76ac16bef8bbe3ef5b1166110ae9f1c0))
* **sessions:** stop sessions from the terminal sessions panel ([789fe2c](https://github.com/syrax90/claude_mobile/commit/789fe2c0e0b651399329c84e5519089ce7b533fb))
* **web:** dictate more inserts at the review's cursor ([#737](https://github.com/syrax90/claude_mobile/issues/737)) ([7ca15d7](https://github.com/syrax90/claude_mobile/commit/7ca15d793371ca6a4ebf487f53ce5c8a41d6971f))
* **web:** mic icon, dictate more and a review opt-out; ~700 MB voice memory ([#737](https://github.com/syrax90/claude_mobile/issues/737)) ([a5b49e8](https://github.com/syrax90/claude_mobile/commit/a5b49e8c0a0c0d56a4a9ec2a84c8d570c4b55403))
* **web:** mic icon, dictate more and an opt-out of the dictation review ([#737](https://github.com/syrax90/claude_mobile/issues/737)) ([63a4d36](https://github.com/syrax90/claude_mobile/commit/63a4d36642ca46f2b131b7b2a741cd6fa8b58669))
* **web:** pin and unpin icons on the sessions panel toggle ([7de57c9](https://github.com/syrax90/claude_mobile/commit/7de57c99aaa1b038906e8496a63f2ac0d330144e))
* **web:** pin and unpin icons on the sessions panel toggle ([ba916a2](https://github.com/syrax90/claude_mobile/commit/ba916a239b9b350b2f332b234c7c2a69eb450f71))


### Bug Fixes

* **sessions:** harden stop-from-panel against races and already-gone sessions ([e581d20](https://github.com/syrax90/claude_mobile/commit/e581d2009f49121890ce257bb5f421fd7e07125e))
* **web:** put the sessions panel stop button inside the row, like Android ([29d6dd4](https://github.com/syrax90/claude_mobile/commit/29d6dd4bc3d53fa097fb35ecc9ec80eaee1e555c))
* **web:** put the sessions panel stop button inside the row, like Android ([777e32b](https://github.com/syrax90/claude_mobile/commit/777e32b0b7d641a0a0dcad32762ad330ea43520e))

## [0.1.12](https://github.com/syrax90/claude_mobile/compare/web-v0.1.11...web-v0.1.12) (2026-10-19)


### Features

* add Focus view toggle and collapsible Advanced group to session launch ([eff1cec](https://github.com/syrax90/claude_mobile/commit/eff1cecbc3b109044c58ba5b54a328de4a611e30))
* add Focus view toggle and collapsible Advanced group to session launch ([166acfa](https://github.com/syrax90/claude_mobile/commit/166acfa071e61ba1a4a35bddea8ac8ba0ffaf8b3))
* sessions panel for switching sessions from the terminal (Android, iOS, web) ([81d847d](https://github.com/syrax90/claude_mobile/commit/81d847d6f67a83c9ea09a8bb125156b0ee684e44))
* sessions panel for switching sessions from the terminal (Android, iOS, web) ([87e572f](https://github.com/syrax90/claude_mobile/commit/87e572fa192a64c7a466d1447596d874cf5f0ee6))


### Bug Fixes

* **web:** add spacing between Claude Code Advanced options ([712d8e4](https://github.com/syrax90/claude_mobile/commit/712d8e4ac1251605b5e8286dec8cc471a67ae722))
* **web:** add spacing between Claude Code Advanced options ([f59745c](https://github.com/syrax90/claude_mobile/commit/f59745cbea65a858b6bed3e8558d91754fdcef5e))

## [0.1.11](https://github.com/syrax90/claude_mobile/compare/web-v0.1.10...web-v0.1.11) (2026-10-17)


### Features

* suggest existing folders while typing project and custom paths ([4f13cfc](https://github.com/syrax90/claude_mobile/commit/4f13cfc1e729eb026f982d3f991a3b8976153e9f))
* suggest existing folders while typing project and custom paths ([6f2bb9e](https://github.com/syrax90/claude_mobile/commit/6f2bb9e1e5db9b14e066e3986031ae4d2ce1f7ea))


### Bug Fixes

* close folder suggestions on Done and word paths for Windows agents ([78740a9](https://github.com/syrax90/claude_mobile/commit/78740a9ffb2271259eaf64c26d9388fb23a6496b))
* close folder suggestions on Done and word paths for Windows agents ([f1ccacc](https://github.com/syrax90/claude_mobile/commit/f1ccacce058bf59f4aa869926e5bb0de8b65abf3))

## [0.1.10](https://github.com/syrax90/claude_mobile/compare/web-v0.1.9...web-v0.1.10) (2026-10-15)


### Features

* let removing an agent also uninstall it from its host ([f2addc4](https://github.com/syrax90/claude_mobile/commit/f2addc424dd34644e34000a360705497431b03d8))
* let removing an agent also uninstall it from its host ([51d77ac](https://github.com/syrax90/claude_mobile/commit/51d77ac05d19d51a39754bf8f7e94a57984ae25f))


### Bug Fixes

* stop a retained hidden client from resizing the PTY when another client attaches ([cb21cfb](https://github.com/syrax90/claude_mobile/commit/cb21cfbf09742c4874446d8c1555a54a855f80c4))
* stop a retained hidden client from resizing the PTY when another client attaches ([e134336](https://github.com/syrax90/claude_mobile/commit/e134336abbab00bfabfc9cecdac56d79fe9eef10))

## [0.1.9](https://github.com/syrax90/claude_mobile/compare/web-v0.1.8...web-v0.1.9) (2026-09-30)


### Bug Fixes

* **web:** declare app.mobaide.com/ as the SPA's canonical URL ([c22bf08](https://github.com/syrax90/claude_mobile/commit/c22bf0824a25177c8f3a7fc007a20691957050f0))
* **web:** declare app.mobaide.com/ as the SPA's canonical URL ([a499bbc](https://github.com/syrax90/claude_mobile/commit/a499bbc858ed77ba114bc13501b66b5d16a6c905))

## [0.1.8](https://github.com/syrax90/claude_mobile/compare/web-v0.1.7...web-v0.1.8) (2026-09-22)


### Features

* **agent,android,ios,web:** delete remote branches, remove worktrees and show branches as an A→Z folder tree on the project Git screen ([fec2fab](https://github.com/syrax90/claude_mobile/commit/fec2fabf8405ae14153bc38d91c4874081c7682e))
* **agent,android,ios,web:** delete remote branches, remove worktrees and show branches as an A→Z folder tree on the project Git screen ([1f6de49](https://github.com/syrax90/claude_mobile/commit/1f6de49d16b956b0bf1e1ed0ede6f1a5b300202a))
* **agent,android,ios,web:** fetch, pull and push as background jobs with streamed progress from the in-session Changes screen ([20bd4f1](https://github.com/syrax90/claude_mobile/commit/20bd4f1d42a78c8b27d98f4ecef3899ad982c225))
* **agent,android,ios,web:** fetch, pull and push as background jobs with streamed progress from the in-session Changes screen ([f72f22d](https://github.com/syrax90/claude_mobile/commit/f72f22d5c5885885c796b6e5fdc82b58e3228073))
* **agent,android,ios,web:** manage branches from the project Git screen — remote branches, create and check out ([97fe98f](https://github.com/syrax90/claude_mobile/commit/97fe98f6481a1f576e54663bac8c8dafff7a2815))
* **agent,android,ios,web:** manage branches from the project Git screen — remote branches, create and check out ([e5c5953](https://github.com/syrax90/claude_mobile/commit/e5c59537944ae94f2b18f68d6a2bddf43a1725c6)), closes [#677](https://github.com/syrax90/claude_mobile/issues/677)
* **agent,android,ios,web:** rebase onto a branch with continue/abort driven by the reported repo state ([c68e318](https://github.com/syrax90/claude_mobile/commit/c68e31897e3def04ef560534c30ae9dd4474b498))
* **agent,android,ios,web:** rebase onto a branch with continue/abort driven by the reported repo state ([f6db316](https://github.com/syrax90/claude_mobile/commit/f6db316b2fecaf619716421b1e960e383765a2a2)), closes [#678](https://github.com/syrax90/claude_mobile/issues/678)
* **agent,android,ios,web:** resolve rebase conflicts in the app with a whole-file editor, whole-file picks and Restore conflict ([f411e87](https://github.com/syrax90/claude_mobile/commit/f411e87cd7698961fc9cc0a36de9cd86a475e6e5))
* **agent,android,ios,web:** resolve rebase conflicts in the app with a whole-file editor, whole-file picks and Restore conflict ([58fca0e](https://github.com/syrax90/claude_mobile/commit/58fca0e1e461cfeaf644715ac12758fe700cad4a))
* **agent,android,ios,web:** stage, unstage, discard and commit from the in-session Changes screen ([0721ebb](https://github.com/syrax90/claude_mobile/commit/0721ebba30bb299eae9c4f05e387f9574d948c5d))
* **agent,android,ios,web:** stage, unstage, discard and commit from the in-session Changes screen ([58ec5bb](https://github.com/syrax90/claude_mobile/commit/58ec5bb165b68a2cb7a64826a7e97371de018e00))


### Bug Fixes

* **agent,android,ios,web:** decide rebase stops from repository state and hide rebase actions without rebase details ([66c7c1c](https://github.com/syrax90/claude_mobile/commit/66c7c1c3df50847354a3d1b4a6fd3301ac685926))
* **agent,android,ios,web:** offer Restore conflict only at a live conflict stop, cap the resolver's write on the encoded bytes and warn when a saved draft was overwritten ([53dabf1](https://github.com/syrax90/claude_mobile/commit/53dabf1f79a513487b2611f85f7cf89e3b8a3f17))
* **agent,android,ios,web:** pick rebase targets by full ref and list branches by exact name ([49480d9](https://github.com/syrax90/claude_mobile/commit/49480d9808da111b162695838aa1aa80e85d5c82))
* **agent,android,ios,web:** recreate a pruned upstream on push and hide pull follow-ups without one ([1d15359](https://github.com/syrax90/claude_mobile/commit/1d153598c5b5deb31af45b2be331f94ffef4d145))
* **android,ios,web:** offer only branch-backed rows as a new branch's start point ([739c131](https://github.com/syrax90/claude_mobile/commit/739c131ed3af95ecb3e8908baa881985306c9fbf))

## [0.1.7](https://github.com/syrax90/claude_mobile/compare/web-v0.1.6...web-v0.1.7) (2026-09-14)


### Features

* **agent,android,ios,web:** raise the diff ceiling and add a Full file switch to Git Changes ([2e9ac53](https://github.com/syrax90/claude_mobile/commit/2e9ac53fcea55d382e6daafffbe984a5adaa9034))
* **agent,android,ios,web:** raise the diff ceiling and add a Full file switch to Git Changes ([41758ac](https://github.com/syrax90/claude_mobile/commit/41758ac473dec3772ab8c3c32182e2c1d8b33ced))
* **agent:** add session-scoped read-only git status/diff API ([0f87c33](https://github.com/syrax90/claude_mobile/commit/0f87c338516de5f455c042e4061a717ac1229869))
* **web:** add the in-session Git Changes viewer behind a terminal ⋯ menu ([0947270](https://github.com/syrax90/claude_mobile/commit/0947270606ac977b950535a00ac2fdc693c135cd))
* **web:** create a project from the new-session wizard ([b35034d](https://github.com/syrax90/claude_mobile/commit/b35034d60bdc9c8e72bf6110234e97b09bc6f5bf))
* **web:** create a project from the new-session wizard ([e163a4d](https://github.com/syrax90/claude_mobile/commit/e163a4d1fad243a538a4acb4fdd4334668e4cccb))


### Bug Fixes

* **web,android,ios:** hide the diff Context control when it can't change the diff ([ae0633b](https://github.com/syrax90/claude_mobile/commit/ae0633b123a7981fdac0e4ec100b40bc9f487c4e))

## [0.1.6](https://github.com/syrax90/claude_mobile/compare/web-v0.1.5...web-v0.1.6) (2026-09-04)


### Features

* in-app "Agent paired" conversion via Firebase Analytics (Stage 5) ([50a74de](https://github.com/syrax90/claude_mobile/commit/50a74dea63f69efbc447dee2252ef22b2b30604e))
* **server:** upload an "Agent paired" Google Ads conversion on first pairing ([c4514bb](https://github.com/syrax90/claude_mobile/commit/c4514bbadf249cddaf325641981c7e048b55ddb9))
* **server:** upload an "Agent paired" Google Ads conversion on first pairing ([ba949b0](https://github.com/syrax90/claude_mobile/commit/ba949b0d59d977e53a6f0efc2d76734a566dead9))
* **web:** create a prompt template from inside a session ([c39f066](https://github.com/syrax90/claude_mobile/commit/c39f0662f6d4eef7583411d8fcd01538b21c3876))
* **web:** create a prompt template from inside a session ([a98d33e](https://github.com/syrax90/claude_mobile/commit/a98d33e8f7a512e4f8cf40ad812e7728f12d4092))
* **web:** mirror the first-pairing event and GET /api/auth/me ([6592ba5](https://github.com/syrax90/claude_mobile/commit/6592ba5f526b7a7e6c65f8917def2131938d715e))


### Bug Fixes

* **server:** bind ad consent to the visitor's network, revalidate before retries, guard late consent responses ([615d99e](https://github.com/syrax90/claude_mobile/commit/615d99e9983f3c0e573af0c1c8e5d0e197a7c097))
* **server:** issue the ad-attribution cookie server-side, signed and same-origin only ([22f8818](https://github.com/syrax90/claude_mobile/commit/22f88187875b622d3c54d3079cbc322630056b7e))
* **server:** propagate consent withdrawal, trust Cloudflare edges, revalidate under the send lock, match the click window ([7c7d30b](https://github.com/syrax90/claude_mobile/commit/7c7d30b54dceaa8fbda04cbeb035207cad800b11))
* **web:** derive the pairing origin, and keep a paste when storage is denied ([07f2511](https://github.com/syrax90/claude_mobile/commit/07f2511cd3d4b87f2314d87c2f8f2acd7572fb9c))
* **web:** make the sample payload's relay URL a placeholder too ([b26cac8](https://github.com/syrax90/claude_mobile/commit/b26cac8f8ac4e9ec5acf99143c6d3845874d8f1c))
* **web:** show the "No agents yet" state as an ordered setup guide ([7e74284](https://github.com/syrax90/claude_mobile/commit/7e742844a732c682b96f87c414adf668411962bf))
* **web:** show the "No agents yet" state as an ordered setup guide ([7a442e8](https://github.com/syrax90/claude_mobile/commit/7a442e8f9542c44615f8efb42ce0ddc91987b09a))

## [0.1.5](https://github.com/syrax90/claude_mobile/compare/web-v0.1.4...web-v0.1.5) (2026-08-30)


### Bug Fixes

* **android,ios,web:** never report a paired, online agent as a failed pairing ([efabb00](https://github.com/syrax90/claude_mobile/commit/efabb00ef2ab51219253b1ee17b71e0d80bbfef2))
* **android,ios,web:** never report a paired, online agent as a failed pairing ([8e83bfd](https://github.com/syrax90/claude_mobile/commit/8e83bfd82c03fd1cf4594e997afb50c68bc48389))

## [0.1.4](https://github.com/syrax90/claude_mobile/compare/web-v0.1.3...web-v0.1.4) (2026-08-27)


### Features

* advertise models_pending while the agent's model warmup outlasts the version wait ([e6170d7](https://github.com/syrax90/claude_mobile/commit/e6170d7e83641876c8ef900523e56d63801d8b94))
* **clients:** hide non-actionable account/version details from users ([0986c7b](https://github.com/syrax90/claude_mobile/commit/0986c7b433e2b58f2558930b88fe05b003965d81))
* **clients:** warn that externally started sessions won't appear ([f2a41f8](https://github.com/syrax90/claude_mobile/commit/f2a41f8e3d0a6b62f5dbb55fdb0557e6c116d790))
* **web,central_server:** retire portal auth, point Sign in at the web app ([c8183c5](https://github.com/syrax90/claude_mobile/commit/c8183c59154ea089d78f59655db5f79e049d67da))
* **web:** advance the create wizard as soon as a project is picked ([fab7cf3](https://github.com/syrax90/claude_mobile/commit/fab7cf31c0f021877c03529b4db1df9ce78f74c0))
* **web:** remove the terminal selection toolbar ([cf7df24](https://github.com/syrax90/claude_mobile/commit/cf7df24c00e933f12c29be3787826756f2165a9a))


### Bug Fixes

* **android,ios,web:** reconcile persisted catalog efforts against detail-less agents ([df2393f](https://github.com/syrax90/claude_mobile/commit/df2393f6056a75207e48a5987b9512abaf513f41))
* **android,ios,web:** warn that externally started sessions won't appear ([034f677](https://github.com/syrax90/claude_mobile/commit/034f677d281bfda47e3175794e23b760bf61889d))
* **clients:** hide non-actionable account/version details from users ([bd35511](https://github.com/syrax90/claude_mobile/commit/bd35511ea381ad5b7739eda42f44f33c99d3b890))
* Codex model picker missed current models (gpt-5.6-*) — enumerate without --json, advertise per-model efforts ([7dad428](https://github.com/syrax90/claude_mobile/commit/7dad4285374b5b567fbb56cb7830805d3b41e529))
* harden the codex effort reconcile against races, stale catalogs, and cold caches ([8fd8452](https://github.com/syrax90/claude_mobile/commit/8fd8452cc1f83878d7ad93760592da193aeb210a))
* **mobaide_agent,android,ios,web:** enumerate Codex models without --json, advertise per-model efforts ([bde0c30](https://github.com/syrax90/claude_mobile/commit/bde0c3032fec462ece892c1b94bc4f458499cca1))
* name the session by its label in stop and busy dialogs ([5edb148](https://github.com/syrax90/claude_mobile/commit/5edb1486a35165267e959806fe00b7d8d5253ff4))
* name the session by its label in stop and busy dialogs ([65684b3](https://github.com/syrax90/claude_mobile/commit/65684b37debd5878d5b6cf888f9d0b163a0a2d71))
* **web,central_server:** retire portal auth, point Sign in at the web app ([3608e64](https://github.com/syrax90/claude_mobile/commit/3608e649833ae1e793449e4f0fa9f6ea7a9e71c6))
* **web,ios:** scope the capability cache to the visit, keep a restored codex model renderable ([6c05cd2](https://github.com/syrax90/claude_mobile/commit/6c05cd2db4d40974cb55bf63e889e0e0161bec71))
* **web:** advance the create wizard as soon as a project is picked ([be8759d](https://github.com/syrax90/claude_mobile/commit/be8759d184934606bf1d09e6282fa36d82f0df87))
* **web:** clip the opaque frame around the Google sign-in button ([e275630](https://github.com/syrax90/claude_mobile/commit/e275630a8395f313c1a9239c2a00a55187935195))
* **web:** clip the opaque frame around the Google sign-in button ([b863154](https://github.com/syrax90/claude_mobile/commit/b863154038e6b42796743d59e605bb4361bd195d))
* **web:** copy picked template to system clipboard ([ef8aa28](https://github.com/syrax90/claude_mobile/commit/ef8aa281affa15d81f3041afe4d940bf04edd32b))
* **web:** guard the browser's own copy on an unsettled screen ([4413a31](https://github.com/syrax90/claude_mobile/commit/4413a31ece3db0fc517579b3fdf579c12301ca4b))
* **web:** hide the branch name field until a worktree is requested ([4f3cfff](https://github.com/syrax90/claude_mobile/commit/4f3cfffa314e0c67cc69b91414ec77f022489ab4))
* **web:** hide the branch name field until a worktree is requested ([2d2979b](https://github.com/syrax90/claude_mobile/commit/2d2979b1f7d81da43001768c87ddb4f721d9dca6))
* **web:** keep the browser signed in after the last tab closes ([faabf10](https://github.com/syrax90/claude_mobile/commit/faabf103df5ba2b7241e221e430d9a08edf9a77c))
* **web:** match app icon and header mark to the marketing site ([d58b71a](https://github.com/syrax90/claude_mobile/commit/d58b71a100e90e5162d691b3ef46ceb2a35e2105))
* **web:** re-arm the deletion notice after the login screen reads it ([f26fd01](https://github.com/syrax90/claude_mobile/commit/f26fd0149edc39ce5109a0c0645dea2291a190a7))
* **web:** relay the deletion notice to peer tabs ([fcc0dcb](https://github.com/syrax90/claude_mobile/commit/fcc0dcb9931b25eb84d1c4ec46fd913e1bbd9592))
* **web:** remove the terminal selection toolbar ([eb6d530](https://github.com/syrax90/claude_mobile/commit/eb6d5301d16c5305bd41fe8f78b2100d7c76ca46))
* **web:** replace the theme toggle with a direct three-way picker ([6ddc901](https://github.com/syrax90/claude_mobile/commit/6ddc90148829813260a8f0d1641d47c523ada5e3))
* **web:** replace the theme toggle with a direct three-way picker ([73e3ada](https://github.com/syrax90/claude_mobile/commit/73e3ada46a3cbac80412ca1babf12c9894b6116f))
* **web:** revoke the session cookie on rejected admin login and rescue a transient boot ([a4a41f0](https://github.com/syrax90/claude_mobile/commit/a4a41f078d99888abf43ddf9f69653af78cdb03d))
* **web:** scope the deletion correction to the account it belongs to ([1697050](https://github.com/syrax90/claude_mobile/commit/1697050179b18b57e0b2f2243880cf536807fc86))

## [0.1.3](https://github.com/syrax90/claude_mobile/compare/web-v0.1.2...web-v0.1.3) (2026-08-13)


### Features

* **central_server,mobaide_agent,web,android,ios:** reversed device-code pairing + account trust-key pin (CLA-199) ([6e56f2f](https://github.com/syrax90/claude_mobile/commit/6e56f2f00a3ee8e22825ed18b7b13dc3e9d95cd1))
* make Claude Code --debug flag opt-in via toggle ([36af32b](https://github.com/syrax90/claude_mobile/commit/36af32b1122b2dfc6e57dcce88841c14c97e8d7e))
* purge per-agent recent custom paths on sign-out/account deletion (CLA-258) ([8d7b5a3](https://github.com/syrax90/claude_mobile/commit/8d7b5a3a5f1188c9b431a9ae51c4837552030f4e))
* **web,android,ios:** suspend session PTY sockets when unwatched ([9e385c3](https://github.com/syrax90/claude_mobile/commit/9e385c34509e8f725ff265a66c33e56f4abbeb6b))
* **web:** adopt the portal "modern pixel" design system ([37f1155](https://github.com/syrax90/claude_mobile/commit/37f1155ab43514b7228bdf1fa7abbec9d4d4bca9))
* **web:** draggable scrollback slider in the terminal (WEB-05) ([b7d10bc](https://github.com/syrax90/claude_mobile/commit/b7d10bc8f540b514c2280bf97bb4af3f9dcfd06b))
* **web:** persist per-mode create-session option prefill (CLA-232) ([ee239bb](https://github.com/syrax90/claude_mobile/commit/ee239bbeb6b439120b6f2f7b1d2e6108939623fb))
* **web:** remove shortcuts, command palette and composer; re-home Templates in-session ([cac8c6e](https://github.com/syrax90/claude_mobile/commit/cac8c6efacbbd1d558b6f7b2bc576ce41de46045))
* **web:** remove shortcuts, command palette and composer; re-home Templates in-session ([aeb37a8](https://github.com/syrax90/claude_mobile/commit/aeb37a8cec087f91072aa8741bf7dea1984ad3b0))
* **web:** show recent custom paths in create-session wizard (CLA-256) ([48f59d3](https://github.com/syrax90/claude_mobile/commit/48f59d3a014e025c78d0b34cd035fee2e35a13c0))


### Bug Fixes

* **android,ios,web:** stop replayed OSC 52 from hijacking the clipboard on session open ([309fc93](https://github.com/syrax90/claude_mobile/commit/309fc93d93a95cd1f7ed43010b537c356a4a6f0c))
* **android,ios,web:** stop replayed OSC 52 from hijacking the clipboard on session open ([56a58be](https://github.com/syrax90/claude_mobile/commit/56a58be2ce5d3159e1f110e945c864f77e2e1098))
* **central_server,mobaide_agent,web:** reserve before pairing, keep the nonce, expire locally ([153fee4](https://github.com/syrax90/claude_mobile/commit/153fee4180b381e090b250273e3ff7eb44fce617))
* **central_server,mobaide_agent:** gate the confirm on terminal approval, drop the rotated tunnel ([956630c](https://github.com/syrax90/claude_mobile/commit/956630c37eeee1da487321535364056b72f9d8a0))
* make Claude Code --debug flag opt-in via toggle ([1fa0e8d](https://github.com/syrax90/claude_mobile/commit/1fa0e8df0713abe5c2852f9dcaf33ba22c96837d))
* **web,android,ios:** fix unwatched-suspend regressions from Codex review ([15f37c7](https://github.com/syrax90/claude_mobile/commit/15f37c7860f1962d3306d32d48af58f342481858))
* **web,android,ios:** re-assert PTY size on client-switch edges ([454c420](https://github.com/syrax90/claude_mobile/commit/454c4208bdcfbd4782ace47ba89338e19156cfd5))
* **web,android,ios:** re-assert PTY size on client-switch edges ([7a5fcf0](https://github.com/syrax90/claude_mobile/commit/7a5fcf0db0b920bbc9c4d8d06645276d9bb4dd82))
* **web,ios:** fix inert templates picker via top-layer dialog ([53daf80](https://github.com/syrax90/claude_mobile/commit/53daf80922b328427c933c0a67aa6a09267b8d2f))
* **web,ios:** fix inert templates picker via top-layer dialog ([74b0a6a](https://github.com/syrax90/claude_mobile/commit/74b0a6ae679f07ec049eb926c1e24f7c74b8b61c))
* **web:** address Codex review on the scrollback slider ([5848637](https://github.com/syrax90/claude_mobile/commit/5848637ee88a9a28f275e98f45bf486c30a78aaf))
* **web:** address Codex review round 1 — modal focus return, forced-colors controls, narrow toggle label ([d9826c6](https://github.com/syrax90/claude_mobile/commit/d9826c67b13debe171a9dbd96d6f705ef348f76a))
* **web:** address Codex review round 2 — dialog centering, forced-colors boundaries, backdrop fallback, safe initial focus ([a87d485](https://github.com/syrax90/claude_mobile/commit/a87d48507fd43bc93683c6c4e3d11c5c561b56a0))
* **web:** draggable scrollback slider in the terminal (WEB-05) ([a2c34ec](https://github.com/syrax90/claude_mobile/commit/a2c34ec36c9f98f5a695faad34cb77bb636cde64))
* **web:** keep an in-flight Google sign-in armed across a theme flip ([07bc872](https://github.com/syrax90/claude_mobile/commit/07bc87260e3b5eb5d80247d7b4069db77ff239b7))
* **web:** key drag end on its pointer, drop the idle track out of the hit path ([3ccdd22](https://github.com/syrax90/claude_mobile/commit/3ccdd2221c0218158a904d9ee98cb01c6f041cc5))
* **web:** line the agent status and actions up into columns ([ffa2100](https://github.com/syrax90/claude_mobile/commit/ffa21006c1f98c4c5ff2db7b478e08b8db34009b))
* **web:** line the agent status and actions up into columns ([3e676ea](https://github.com/syrax90/claude_mobile/commit/3e676ea80eb90958804de58bd897ef94e2a75e41))
* **web:** make template/selection inserts refusal-safe; jump to tail on insert ([d0b3582](https://github.com/syrax90/claude_mobile/commit/d0b35822ca95e75dd85145978ae982033ac251fa))
* **web:** show a working scroll control in full-screen sessions ([23cb5f0](https://github.com/syrax90/claude_mobile/commit/23cb5f04fa2684e868402f4e7843b270c0e282a1))
* **web:** show a working scroll control in full-screen sessions ([6dc1823](https://github.com/syrax90/claude_mobile/commit/6dc1823982d0723dd9e1ba6a35df4cc20206170a))
* **web:** show recent custom paths in create-session wizard (CLA-256) ([2d6cbb8](https://github.com/syrax90/claude_mobile/commit/2d6cbb8977ee372d11a329d35ff4e0e86347ccea))
* **web:** undamped pixel wheel and focus-safe track paging ([5ec3af2](https://github.com/syrax90/claude_mobile/commit/5ec3af24a529d7f576b0659f49f5b22edaa76d19))

## [0.1.2](https://github.com/syrax90/claude_mobile/compare/web-v0.1.1...web-v0.1.2) (2026-08-09)


### Features

* **web,android,ios:** desktop keyboard & shortcuts, shared chord fixture, CLA-158 (CLA-197) ([1157916](https://github.com/syrax90/claude_mobile/commit/115791676121559b70ad5310b3a928bcaa994a42))
* **web,central_server:** Sign in with Apple on the SPA and portal (CLA-198) ([edd1c59](https://github.com/syrax90/claude_mobile/commit/edd1c59fcc5ed9be14f93bdff5b5c87ef152c0af))
* **web,mobaide_agent:** auto scan monitor, attention notifications, and settings (CLA-196) ([d6d257f](https://github.com/syrax90/claude_mobile/commit/d6d257f79ea222db612f4e735486ae45ff75d11f))
* **web:** agents & pairing phase 1 — /pair and /agents routes (CLA-194) ([5dfa073](https://github.com/syrax90/claude_mobile/commit/5dfa073e3badde4cccdbe5a4668613d6cfaec7a9))
* **web:** projects, git items & prompt templates — CRUD, accessible reorder, tri-state updates (CLA-195) ([a2fd525](https://github.com/syrax90/claude_mobile/commit/a2fd525999439290564a4fb63a187585c540e193))
* **web:** realtime protocol core — WS manager, binary terminal codec, golden fixtures in CI (CLA-191) ([6807e5d](https://github.com/syrax90/claude_mobile/commit/6807e5d9b1b02999c3fdfd3a7d2ddd4205bb6caf))
* **web:** sessions list, auto-resume and the six-branch create wizard (CLA-193) ([9c1bac4](https://github.com/syrax90/claude_mobile/commit/9c1bac4b9a828b1ec9f53ccf9dce9f1e929d44ab))
* **web:** terminal screen on xterm.js 6 — replay, follow mode, unread badge, copy/paste (CLA-192) ([69495ad](https://github.com/syrax90/claude_mobile/commit/69495ada1d8120d52e937c14cfbb1596705ae3be))


### Bug Fixes

* **agent:** stop auto-creating a session for an unknown relay session_id ([a6a6001](https://github.com/syrax90/claude_mobile/commit/a6a60019f88621d51605376bf7784a406131bb8c))
* **agent:** stop auto-creating a session for an unknown relay session_id ([35a433b](https://github.com/syrax90/claude_mobile/commit/35a433bbe65184b8ed93114888bf530407c316fe))
* **android,web:** resolve the header label on cold start, drop it on route change ([01e696e](https://github.com/syrax90/claude_mobile/commit/01e696ebcad1e717e3bd3bcccc7d98339cc1c355))
* **ios,android,web:** name the terminal header by session title, not id ([0ea96ff](https://github.com/syrax90/claude_mobile/commit/0ea96ff697d7c9fdb3a9aadcd3c62b030fbe3a0b))
* **ios,android,web:** name the terminal header by session title, not id ([b32a097](https://github.com/syrax90/claude_mobile/commit/b32a097bfd7cfb26472d95e7d12eb67c8d26fa30))
* **web:** address Codex review round 1 on CLA-191 — token refresh outcome, agent token rotation, reachability probe-gate, version re-probe ([5f57582](https://github.com/syrax90/claude_mobile/commit/5f57582af7a8c9364000b97de06d387d369fc329))
* **web:** address Codex review round 1 on CLA-192 — IME Enter, LRU touch, reattach size, replay gates ([5b7b7ba](https://github.com/syrax90/claude_mobile/commit/5b7b7ba03b2a098f508dbe3d9bf38ade773319b0))
* **web:** address Codex review round 1 on CLA-193 - agent-token minting, snapshot race, add_dirs gate ([bba9ebb](https://github.com/syrax90/claude_mobile/commit/bba9ebb79e702ec90797bf78e328ecdc49e7adcc))
* **web:** address Codex review round 2 on CLA-191 — reachability probe races, unbounded agent retry, cross-tab token resurrection ([e063ee3](https://github.com/syrax90/claude_mobile/commit/e063ee30f2a4de973bb61350978642d87bd2323e))
* **web:** address Codex review round 2 on CLA-192 — floating selection bar, stdin gate mirrored into xterm ([6e8340d](https://github.com/syrax90/claude_mobile/commit/6e8340d1e65cbb15f65e63a12c92d543582b43f3))
* **web:** address Codex review round 2 on CLA-193 — draft/URL reconciliation, E2E token stub ([5a8b2f5](https://github.com/syrax90/claude_mobile/commit/5a8b2f5f1d4aa3cf2046ae481ed2091700e38a21))
* **web:** address Codex review round 3 on CLA-191 — onlineManager ownership, agent token storage-fallback merge, fractional seq truncation ([70212e4](https://github.com/syrax90/claude_mobile/commit/70212e4e5fc4c591674075418f109635d275e019))
* **web:** address Codex review round 3 on CLA-192 — restore terminal focus after selection actions, guard the favourite toggle ([83be3d3](https://github.com/syrax90/claude_mobile/commit/83be3d30f3a153dc818ebd5bbf89ec828b148735))
* **web:** address Codex review round 3 on CLA-193 — effort-ladder parity, offline guards, model options ([a3af34a](https://github.com/syrax90/claude_mobile/commit/a3af34a62d4fc56947904151cb808716d1b96393))
* **web:** address Codex review round 4 on CLA-192 — fixed dark terminal palette, replay-drain guard for all selection actions, composer focus ([3383a2f](https://github.com/syrax90/claude_mobile/commit/3383a2f27d4e729879c38ec1b01fd7ade60c5d17))
* **web:** address Codex review round 4 on CLA-193 — cache races and in-flight guards ([8211388](https://github.com/syrax90/claude_mobile/commit/82113887589bc5a1978916a9161f2a9c7e9446f3))
* **web:** address Codex review round 5 on CLA-192 — per-row favourite guard, composer focus on template insert ([fc1abb7](https://github.com/syrax90/claude_mobile/commit/fc1abb702d24d099c64669b7b6e6d412bb2d4a40))
* **web:** address Codex review round 5 on CLA-193 — close the Codex dialog on a non-auth failure ([d20797d](https://github.com/syrax90/claude_mobile/commit/d20797d49d7681bca156084899065dba33c18276))
* **web:** use the destructured binding in clearSnapshot so eslint passes ([458c578](https://github.com/syrax90/claude_mobile/commit/458c578496f3be9901f6f17d0958e176aad82fb6))

## [0.1.1](https://github.com/syrax90/claude_mobile/compare/web-v0.1.0...web-v0.1.1) (2026-08-03)


### Features

* **web:** auth & account — email/password + Google Sign-In, dual-axis tokens, devices, account deletion (CLA-190) ([7ab4df6](https://github.com/syrax90/claude_mobile/commit/7ab4df654dae97cf326c1679329c8864b53b8606))
* **web:** bootstrap web/ workspace (WEB-01) ([31cc00e](https://github.com/syrax90/claude_mobile/commit/31cc00ead90e8cfba269271c729ce91a2ae44170))
* **web:** bootstrap web/ workspace (WEB-01) ([c52b6ce](https://github.com/syrax90/claude_mobile/commit/c52b6ced2be7a968de05b9586f6d57068c4effb5))


### Bug Fixes

* **server,web:** address Codex review on CLA-190 — schema migration, refresh races, GIS recovery ([a25c44f](https://github.com/syrax90/claude_mobile/commit/a25c44ff1d0803b4ca79352e742cd0b92cd75a84))
* **server,web:** address Codex review round 2 on CLA-190 — cross-account session, grace copy, resend cooldown ([e9e7bb6](https://github.com/syrax90/claude_mobile/commit/e9e7bb6eb0b53a9d068cd70c836be5826ab8d138))
* **server,web:** address Codex review round 4 on CLA-190 — alembic mirror, iOS UA detection, delete copy ([622b5e7](https://github.com/syrax90/claude_mobile/commit/622b5e7fb4e4806030e5875f608d561e45f7b8e8))
* **web:** address Codex review round 3 on CLA-190 — cross-account query cache, agent-token memory fallback ([0749efd](https://github.com/syrax90/claude_mobile/commit/0749efdd3dba4926b97d5ed59f33f3ab2d3d7f90))
* **web:** address Codex review round 5 on CLA-190 — boot/logout race, late GIS credential, agent-token write guard ([59cd0b2](https://github.com/syrax90/claude_mobile/commit/59cd0b281a7c377b931038f25f402771c57a510a))
* **web:** sanitize persisted theme preference on hydration ([59bc9bf](https://github.com/syrax90/claude_mobile/commit/59bc9bff7f85d456ddaad518fae6ab0d2e5ad278))
* **web:** split API auth into user/agent token seams; narrow engines to lockfile intersection ([9af400f](https://github.com/syrax90/claude_mobile/commit/9af400f0d1a1b7a1a35ea3250d6fd2c41cddab39))
