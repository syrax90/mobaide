# Changelog

## [1.1.27](https://github.com/syrax90/mobaide/compare/ios-v1.1.26...ios-v1.1.27) (2027-01-02)


### Features

* **agent,android,ios,web:** rich answers in Cursor, Antigravity, GitHub Copilot, Pi, OpenCode and Junie chats ([#1331](https://github.com/syrax90/mobaide/issues/1331)) ([a77690c](https://github.com/syrax90/mobaide/commit/a77690c98c96288a9905edaeab507c6509dbf028))
* **agent,server,android,ios,web:** accept only enrolled devices over the secure channel by default ([#1242](https://github.com/syrax90/mobaide/issues/1242)) ([#1255](https://github.com/syrax90/mobaide/issues/1255)) ([fb0ea57](https://github.com/syrax90/mobaide/commit/fb0ea574a52fbd37cdbeca5bcb19d0db7630b964))


### Bug Fixes

* **agent:** clear git locks on Windows too, keep branches with one folder name apart ([#1334](https://github.com/syrax90/mobaide/issues/1334)) ([7ea9f33](https://github.com/syrax90/mobaide/commit/7ea9f334eadef9cd6386fe3a3bc1ff7cfd7387ab))
* **android,ios,web:** keep the encryption keys of an account over a sign-out ([#1312](https://github.com/syrax90/mobaide/issues/1312)) ([38e4d96](https://github.com/syrax90/mobaide/commit/38e4d969e9b583a5b2b44abd78b81eab31701ea2))
* **android:** say that the user must cancel a scheduled account deletion ([#1304](https://github.com/syrax90/mobaide/issues/1304)) ([768be64](https://github.com/syrax90/mobaide/commit/768be6451e500f16f8dee9b6460c581b48179de3))
* **ios:** get alerts after leaving the app, keep running actions on a short switch, and fix the panel swipe ([#1298](https://github.com/syrax90/mobaide/issues/1298)) ([2240c53](https://github.com/syrax90/mobaide/commit/2240c53347e402c17ff0d5799b72fce6fb8a2d59))
* **ios:** show correct notices, readable network errors and a true resend countdown on the sign-in screens ([#1300](https://github.com/syrax90/mobaide/issues/1300)) ([0c3d514](https://github.com/syrax90/mobaide/commit/0c3d514b4eb52202ac775f8711c85d6c201b7a37))

## [1.1.26](https://github.com/syrax90/mobaide/compare/ios-v1.1.25...ios-v1.1.26) (2026-12-31)


### Features

* **agent,android,ios,web:** add a Copilot Fusion tier choice to GitHub Copilot sessions ([#1202](https://github.com/syrax90/mobaide/issues/1202)) ([#1263](https://github.com/syrax90/mobaide/issues/1263)) ([9caa3df](https://github.com/syrax90/mobaide/commit/9caa3df726c9ee795bcd40753e9cd46cb74440d7))
* **agent,android,ios,web:** reopen open chats after an agent restart ([#1040](https://github.com/syrax90/mobaide/issues/1040)) ([#1265](https://github.com/syrax90/mobaide/issues/1265)) ([d6f5f68](https://github.com/syrax90/mobaide/commit/d6f5f68e83e86c7783954cbac991c8d576382bce))
* **agent,android,ios,web:** show Claude and Codex plan usage in chat ([#1197](https://github.com/syrax90/mobaide/issues/1197)) ([#1264](https://github.com/syrax90/mobaide/issues/1264)) ([e92f3ba](https://github.com/syrax90/mobaide/commit/e92f3ba3e84d31bee8347d004abb224d2df79d5a))
* **agent,server,android,ios,web:** add rich-answer cards to Claude and Codex chat answers ([#1150](https://github.com/syrax90/mobaide/issues/1150)) ([#1272](https://github.com/syrax90/mobaide/issues/1272)) ([111d3c8](https://github.com/syrax90/mobaide/commit/111d3c87890cf5d3cfd200e5ac4b7ab698cdd004))
* **android,ios,web:** green usage bars on mobile and an icon for Rich answers ([#1307](https://github.com/syrax90/mobaide/issues/1307)) ([0668121](https://github.com/syrax90/mobaide/commit/0668121b3ce92469da48af7074474af3bf7cdaf5))


### Bug Fixes

* **ios:** give Rich answers its own section on the New Session screen ([#1309](https://github.com/syrax90/mobaide/issues/1309)) ([5c94d46](https://github.com/syrax90/mobaide/commit/5c94d468f467ec0b741214027c15280e1a78a9a0))

## [1.1.25](https://github.com/syrax90/mobaide/compare/ios-v1.1.24...ios-v1.1.25) (2026-12-24)


### Features

* **agent,server,android,ios,web:** allow dev-server previews on a strict computer with the user's consent ([#1252](https://github.com/syrax90/mobaide/issues/1252)) ([#1256](https://github.com/syrax90/mobaide/issues/1256)) ([ac435be](https://github.com/syrax90/mobaide/commit/ac435beb759badfd07a038545e676f979de737ca))
* **agent,server,android,ios,web:** preview the computer's dev server through the relay ([#1041](https://github.com/syrax90/mobaide/issues/1041)) ([#1149](https://github.com/syrax90/mobaide/issues/1149)) ([c4f0f7e](https://github.com/syrax90/mobaide/commit/c4f0f7e9601dbf04b8a4a7e00ffccc61fc9eff03))
* **android,ios,web:** stop open previews from the agent settings ([#1253](https://github.com/syrax90/mobaide/issues/1253)) ([7f600b0](https://github.com/syrax90/mobaide/commit/7f600b0aba75d52675e21f275f8987c7943536c1))


### Bug Fixes

* **agent,android,ios,web:** say that devices add needs administrator on Windows ([#1258](https://github.com/syrax90/mobaide/issues/1258)) ([830ee70](https://github.com/syrax90/mobaide/commit/830ee7070aed7b4cc368bf6f1e28d52a158989ff))

## [1.1.24](https://github.com/syrax90/mobaide/compare/ios-v1.1.23...ios-v1.1.24) (2026-12-22)


### Features

* **agent,android,ios,web:** add a Refresh button to the base branch picker ([#1193](https://github.com/syrax90/mobaide/issues/1193)) ([b858a8a](https://github.com/syrax90/mobaide/commit/b858a8a3e8a20f54d0a7484f6e515a3df21b137e))
* **agent,server,android,ios,web:** run Claude Code Mode in chat sessions ([#1192](https://github.com/syrax90/mobaide/issues/1192)) ([4908b58](https://github.com/syrax90/mobaide/commit/4908b58ba5d4f48334c37a04e78287b44a6cf8be))


### Bug Fixes

* **agent:** start Claude chats on Windows when npm installed Claude Code ([#1222](https://github.com/syrax90/mobaide/issues/1222)) ([bd30054](https://github.com/syrax90/mobaide/commit/bd3005410704f3ea695f5e1c898c26e9ed3a3a92))

## [1.1.23](https://github.com/syrax90/mobaide/compare/ios-v1.1.22...ios-v1.1.23) (2026-12-19)


### Features

* **agent,server,android,ios,web:** run OpenCode voice cleanup on the default provider's small model ([#1142](https://github.com/syrax90/mobaide/issues/1142)) ([8f2f28d](https://github.com/syrax90/mobaide/commit/8f2f28dc46aab5758469ef3d37fe8878e8377155))
* **server,android,ios,web:** warn about Antigravity terms in the voice-cleanup notice ([#1140](https://github.com/syrax90/mobaide/issues/1140)) ([76a240e](https://github.com/syrax90/mobaide/commit/76a240ec1875a3466c55a55b26763ba86bf425c2))


### Bug Fixes

* **android:** stop the Auto Scan detail replaying its log on reconnect and keep the log following ([#1159](https://github.com/syrax90/mobaide/issues/1159)) ([6df9b0d](https://github.com/syrax90/mobaide/commit/6df9b0d50adc43df2f2d5a8db72e9a1d32122268))
* **ios:** cancel a swiped-away pairing code and reload a computer's device list when it comes online ([#1169](https://github.com/syrax90/mobaide/issues/1169)) ([3aa1219](https://github.com/syrax90/mobaide/commit/3aa121934c110390711bcfcc9f09fa62afbcec4b))
* **ios:** keep stale async answers out of the next account or computer ([#1170](https://github.com/syrax90/mobaide/issues/1170)) ([57112dc](https://github.com/syrax90/mobaide/commit/57112dc3dd2e82c55e10691f4a6fc97ea91ca4b3))
* **ios:** report template save and load results and stop a form-default crash ([#1166](https://github.com/syrax90/mobaide/issues/1166)) ([93930f1](https://github.com/syrax90/mobaide/commit/93930f17400b784f8e79d0917e78a58fdec52833))
* **ios:** restart the Auto Scan detail when a reconnect lists a new run ([#1186](https://github.com/syrax90/mobaide/issues/1186)) ([5faa307](https://github.com/syrax90/mobaide/commit/5faa307314131b869366785bdc19a1a9d07d3c34))
* **ios:** show a failed template save on the editor sheet ([#1189](https://github.com/syrax90/mobaide/issues/1189)) ([04f9335](https://github.com/syrax90/mobaide/commit/04f9335c7ace59b1e17235575b5f235feae657ef))
* **ios:** show the session kind for a blank title and clear a stale "Load more" error ([#1179](https://github.com/syrax90/mobaide/issues/1179)) ([bb9b748](https://github.com/syrax90/mobaide/commit/bb9b7487f0cfe988b78d47bf4e8e5c2f520d938c))
* **ios:** stop a late connection state from unsyncing the sessions list, and fix flaky CI tests ([#1180](https://github.com/syrax90/mobaide/issues/1180)) ([9a7606b](https://github.com/syrax90/mobaide/commit/9a7606b8021d387addd7027731cc7fb0907fd58d))

## [1.1.22](https://github.com/syrax90/mobaide/compare/ios-v1.1.21...ios-v1.1.22) (2026-12-14)


### Features

* **agent,server,android,ios,web:** dismiss another computer's alert when its attention clears ([#1092](https://github.com/syrax90/mobaide/issues/1092)) ([#1133](https://github.com/syrax90/mobaide/issues/1133)) ([947cc19](https://github.com/syrax90/mobaide/commit/947cc19d89d22a1f6be42c2adf7c7e32b3678d3d))
* **agent,server,android,ios,web:** secure channel device approval, approval tickets and strict mode (E2E Stages 3-4) ([#1136](https://github.com/syrax90/mobaide/issues/1136)) ([2cf618f](https://github.com/syrax90/mobaide/commit/2cf618f8d311d31078f6812e1eb35085a450bfa4))
* **android,ios:** answer Allow/Deny on another computer's permission alert ([#1135](https://github.com/syrax90/mobaide/issues/1135)) ([fecf4fe](https://github.com/syrax90/mobaide/commit/fecf4feb3eeb980fc1fa6c308887f9eebdb11261))


### Bug Fixes

* **agent,web,android,ios:** group Auto Scan worktree sessions under their workspace ([#1132](https://github.com/syrax90/mobaide/issues/1132)) ([7af4ade](https://github.com/syrax90/mobaide/commit/7af4adeee86db5063c6e916b00487cc5fc33742b))

## [1.1.21](https://github.com/syrax90/mobaide/compare/ios-v1.1.20...ios-v1.1.21) (2026-12-14)


### Features

* **android,ios:** group the sessions panel as agent → workspace → session ([#1117](https://github.com/syrax90/mobaide/issues/1117)) ([a23cb56](https://github.com/syrax90/mobaide/commit/a23cb56c7f2d804fbb6b96af7dae029b7980fc4c))
* **ios:** show the reorder arrows icon in the new-session wizard ([#1130](https://github.com/syrax90/mobaide/issues/1130)) ([4e05a62](https://github.com/syrax90/mobaide/commit/4e05a6285a32bd343f7a397438db30cc024b2f14))
* **server,web,android,ios:** fold idle workspaces and drag-reorder the sessions tree ([#1128](https://github.com/syrax90/mobaide/issues/1128)) ([ba8ecef](https://github.com/syrax90/mobaide/commit/ba8ecef7a7b965786bc16a6bb17a3bdbe9c325f4))
* **web,ios:** show the reorder arrows icon on the sessions list ([#1129](https://github.com/syrax90/mobaide/issues/1129)) ([bf4d1e3](https://github.com/syrax90/mobaide/commit/bf4d1e30494e3cc27b91433d2fd1443cf108120d))


### Bug Fixes

* **ios:** advance the create-session wizard on the workspace tap that decides it ([#651](https://github.com/syrax90/mobaide/issues/651)) ([#1120](https://github.com/syrax90/mobaide/issues/1120)) ([866fca1](https://github.com/syrax90/mobaide/commit/866fca16c89031813f83d1330eb7218598569a55))

## [1.1.20](https://github.com/syrax90/mobaide/compare/ios-v1.1.19...ios-v1.1.20) (2026-12-11)


### Features

* **agent,android,ios,web:** show OpenCode's model-retry wait in the chat status line ([#1079](https://github.com/syrax90/mobaide/issues/1079)) ([#1085](https://github.com/syrax90/mobaide/issues/1085)) ([048323e](https://github.com/syrax90/mobaide/commit/048323e068e4192003039f713328bd18054153c5))
* **android:** notify for attention on every paired computer ([#1090](https://github.com/syrax90/mobaide/issues/1090)) ([#1096](https://github.com/syrax90/mobaide/issues/1096)) ([40ba9e3](https://github.com/syrax90/mobaide/commit/40ba9e305ba909d4693ec45a9b2b2c3866c3d1d2))
* **ios:** notify for attention on every paired computer ([#1091](https://github.com/syrax90/mobaide/issues/1091)) ([#1097](https://github.com/syrax90/mobaide/issues/1097)) ([b62d049](https://github.com/syrax90/mobaide/commit/b62d049b69e03af05321e05b41ba21f5642a3956))


### Bug Fixes

* **agent,server,android,ios,web:** pick a listed Gemini Low model for Antigravity voice cleanup ([#1074](https://github.com/syrax90/mobaide/issues/1074)) ([#1081](https://github.com/syrax90/mobaide/issues/1081)) ([8426b1d](https://github.com/syrax90/mobaide/commit/8426b1d9f9db3462942c405f3ed3f69424550840))
* **ios,web:** fail WebSockets that do not connect within 30 s ([#1076](https://github.com/syrax90/mobaide/issues/1076)) ([#1095](https://github.com/syrax90/mobaide/issues/1095)) ([ffcbbea](https://github.com/syrax90/mobaide/commit/ffcbbeacbb043154a26a9dc0273cb2735614f9f4))

## [1.1.19](https://github.com/syrax90/mobaide/compare/ios-v1.1.18...ios-v1.1.19) (2026-12-06)


### Features

* **agent,android,ios,web:** optional Gemini API key for Antigravity ([#1043](https://github.com/syrax90/mobaide/issues/1043)) ([#1065](https://github.com/syrax90/mobaide/issues/1065)) ([3ad1b4a](https://github.com/syrax90/mobaide/commit/3ad1b4a3b6d4cb3f727bd7ee84bb473a8175e061))


### Bug Fixes

* **android,ios:** show "offline" instead of a blank list for an offline computer ([#1039](https://github.com/syrax90/mobaide/issues/1039)) ([#1062](https://github.com/syrax90/mobaide/issues/1062)) ([568dca8](https://github.com/syrax90/mobaide/commit/568dca88fe9dcfaffbb0534d9fc6c969bd67eb75))
* **ios:** clear a computer's lists on switch and hold the request channel after failed opens ([#1052](https://github.com/syrax90/mobaide/issues/1052)) ([643fc1c](https://github.com/syrax90/mobaide/commit/643fc1cfcd9012362f0bc8d77d6bbfb2802c009f))

## [1.1.18](https://github.com/syrax90/mobaide/compare/ios-v1.1.17...ios-v1.1.18) (2026-12-05)


### Features

* **android,ios,web:** collapse the key fingerprint of an encrypted computer ([#1049](https://github.com/syrax90/mobaide/issues/1049)) ([10d5ee8](https://github.com/syrax90/mobaide/commit/10d5ee8c8ca1fc7a43f984dd284dc8a291a4795a))


### Bug Fixes

* **android:** read 24-bit and 256-color SGR correctly in Auto Scan log ([#1036](https://github.com/syrax90/mobaide/issues/1036)) ([ddfd223](https://github.com/syrax90/mobaide/commit/ddfd223fcd0b4ba539263cc5b6fc0695b4647c54))
* **server,android,ios,web:** show the encryption state right after pairing ([#1059](https://github.com/syrax90/mobaide/issues/1059)) ([a2b9173](https://github.com/syrax90/mobaide/commit/a2b91738d68dc592e43d3c31edca54b1826f9983))

## [1.1.17](https://github.com/syrax90/mobaide/compare/ios-v1.1.16...ios-v1.1.17) (2026-12-04)


### Features

* **agent,server,android,ios,web:** add the secure channel and turn it on in compatible mode (proto-v8) ([#1046](https://github.com/syrax90/mobaide/issues/1046)) ([c18e263](https://github.com/syrax90/mobaide/commit/c18e26331677828b57538a8e43524fdbfad950b2))

## [1.1.16](https://github.com/syrax90/mobaide/compare/ios-v1.1.15...ios-v1.1.16) (2026-11-30)


### Features

* **agent,android,ios,web:** add a Copilot sandbox switch for shell commands ([#942](https://github.com/syrax90/mobaide/issues/942)) ([384b0c4](https://github.com/syrax90/mobaide/commit/384b0c4d88a23534e076c727bf09bb8e66d2ed9b))
* **android,ios:** open agent settings from each agent's menu in My Agents ([#1019](https://github.com/syrax90/mobaide/issues/1019)) ([77fa383](https://github.com/syrax90/mobaide/commit/77fa38384b69c05723b41a6f3e49f18a212b983e))
* **android,ios:** point to mobaide.com at the top of the install commands sheet ([#1018](https://github.com/syrax90/mobaide/issues/1018)) ([5f7f770](https://github.com/syrax90/mobaide/commit/5f7f7708b09014520d8a3eb21fc1355ff8f6fad8))
* **android,ios:** show @ file suggestions in the chat full-screen editor ([#1026](https://github.com/syrax90/mobaide/issues/1026)) ([7153431](https://github.com/syrax90/mobaide/commit/71534314c479b19467016dc0aa6c0dfb370072d1))

## [1.1.15](https://github.com/syrax90/mobaide/compare/ios-v1.1.14...ios-v1.1.15) (2026-11-28)


### Features

* **agent,android,ios,web:** add @ file mentions to the chat composer ([#1002](https://github.com/syrax90/mobaide/issues/1002)) ([434048d](https://github.com/syrax90/mobaide/commit/434048d4fee92d5d0d0058a81ede76eb6d15af10))
* **agent,android,ios,web:** fork a chat from a chosen answer ([#1001](https://github.com/syrax90/mobaide/issues/1001)) ([18ab4ba](https://github.com/syrax90/mobaide/commit/18ab4bafe97f6d9a0604f6466e36b4893c577b75))
* **agent,server,android,ios,web:** answer chat permission requests from the notification ([#1000](https://github.com/syrax90/mobaide/issues/1000)) ([c4ac9ee](https://github.com/syrax90/mobaide/commit/c4ac9eee8c7f4e81a9db2d16ffb937e44c01f842))

## [1.1.14](https://github.com/syrax90/mobaide/compare/ios-v1.1.13...ios-v1.1.14) (2026-11-27)


### Features

* **agent,android,ios,web:** offer Claude's predicted next prompt as a tap-to-fill chip ([#991](https://github.com/syrax90/mobaide/issues/991)) ([9fdd560](https://github.com/syrax90/mobaide/commit/9fdd5602c0c95a74b904a42b63bff62b953a78d2))
* **agent,server,android,ios:** harden the agent update trust chain ([#996](https://github.com/syrax90/mobaide/issues/996)) ([07ffd63](https://github.com/syrax90/mobaide/commit/07ffd633bb54b79a1db62f90683eb662d245d7f0))

## [1.1.13](https://github.com/syrax90/mobaide/compare/ios-v1.1.12...ios-v1.1.13) (2026-11-25)


### Features

* **agent,android,ios,web:** offer Codex Auto review as a launch choice ([#983](https://github.com/syrax90/mobaide/issues/983)) ([035ace9](https://github.com/syrax90/mobaide/commit/035ace9c934b03028284d102510cf9ed430cdb2d))
* **agent,android,ios,web:** show Claude, Codex and Cursor subagents as cards in chat ([#985](https://github.com/syrax90/mobaide/issues/985)) ([0e31007](https://github.com/syrax90/mobaide/commit/0e310072b5a55562fd158459cf98f662ff3aac53))
* **ios:** select and copy partial text in chat messages ([#986](https://github.com/syrax90/mobaide/issues/986)) ([d222cd5](https://github.com/syrax90/mobaide/commit/d222cd52e2e009471f15ac2e490fba35739f3542))

## [1.1.12](https://github.com/syrax90/mobaide/compare/ios-v1.1.11...ios-v1.1.12) (2026-11-25)


### Features

* **agent,android,ios,web:** keep the computer awake ([#957](https://github.com/syrax90/mobaide/issues/957)) ([83a6d10](https://github.com/syrax90/mobaide/commit/83a6d10d73d3dc318273c6eff3e0a61bf2a62ca1))


### Bug Fixes

* **agent,android,ios,web:** make the No memory toggle turn off Claude Code auto memory ([#978](https://github.com/syrax90/mobaide/issues/978)) ([0d7f422](https://github.com/syrax90/mobaide/commit/0d7f4226cd42fc4412550a31a65621e73c943303))
* **agent,android,ios,web:** show the next scan time on the Auto Scan detail screen ([#956](https://github.com/syrax90/mobaide/issues/956)) ([11fa545](https://github.com/syrax90/mobaide/commit/11fa54591869b3946d649f2d5aa2f5b7d160f7cc))
* **android,ios:** follow a restarted Auto Scan run on the detail screen ([#979](https://github.com/syrax90/mobaide/issues/979)) ([2efffaf](https://github.com/syrax90/mobaide/commit/2efffaf3038d65c94b58ce05b7cd9fce29beef58))
* **ios:** keep the chat composer above the keyboard with a request card ([#954](https://github.com/syrax90/mobaide/issues/954)) ([030363b](https://github.com/syrax90/mobaide/commit/030363b879adedce31211c76d5e498f6fcb78e7a))
* **ios:** keep the chat live after it opens; reconnect a dead socket ([#960](https://github.com/syrax90/mobaide/issues/960)) ([df70d05](https://github.com/syrax90/mobaide/commit/df70d0524295de847a2d438246a774caa183ca8e))

## [1.1.11](https://github.com/syrax90/mobaide/compare/ios-v1.1.10...ios-v1.1.11) (2026-11-23)


### Features

* **server,android,ios,web:** drop the daily limits of cloud voice input ([#950](https://github.com/syrax90/mobaide/issues/950)) ([c94e4ad](https://github.com/syrax90/mobaide/commit/c94e4ad45c811b2d3d40b95cf6cc54c16c4e7072))

## [1.1.10](https://github.com/syrax90/mobaide/compare/ios-v1.1.9...ios-v1.1.10) (2026-11-23)


### Features

* **server,android,ios,web:** add cloud voice input (Mobaide Cloud) ([#948](https://github.com/syrax90/mobaide/issues/948)) ([2bdaa26](https://github.com/syrax90/mobaide/commit/2bdaa26a96932689ddcc38e11f26a8aa218b1fde))

## [1.1.9](https://github.com/syrax90/mobaide/compare/ios-v1.1.8...ios-v1.1.9) (2026-11-22)


### Features

* **agent,android,ios,web:** add API key sign-in for Pi providers ([#944](https://github.com/syrax90/mobaide/issues/944)) ([1377f4a](https://github.com/syrax90/mobaide/commit/1377f4a425690b1f32777c26b2cd7177653570fe))
* **agent,android,ios,web:** continue a Claude chat automatically when the usage limit resets ([#938](https://github.com/syrax90/mobaide/issues/938)) ([bcf8f36](https://github.com/syrax90/mobaide/commit/bcf8f36d07378e44eb0e88ece8553ce2880d7041))
* **agent,android,ios,web:** delete sessions from the Continue a session list ([#943](https://github.com/syrax90/mobaide/issues/943)) ([6b4a0a1](https://github.com/syrax90/mobaide/commit/6b4a0a1aff07eaf18b8c39a55fcb423221eb810a))
* **agent,android,ios,web:** follow background work in OpenCode, Copilot and Antigravity chats ([#936](https://github.com/syrax90/mobaide/issues/936)) ([9ce7e71](https://github.com/syrax90/mobaide/commit/9ce7e712cb1cb74631eb6394930b543d144b8a97))
* **agent,ios:** raise your-turn, approval and activity alerts for Junie terminal sessions ([#945](https://github.com/syrax90/mobaide/issues/945)) ([f2eed77](https://github.com/syrax90/mobaide/commit/f2eed77a48f36ee9ea45c4a2826215c8a50c6a7a))

## [1.1.8](https://github.com/syrax90/mobaide/compare/ios-v1.1.7...ios-v1.1.8) (2026-11-20)


### Features

* **agent,android,ios,web:** include Code Mode in Auto Scan ([#925](https://github.com/syrax90/mobaide/issues/925)) ([c54a267](https://github.com/syrax90/mobaide/commit/c54a267b9037650478a92c7ac42371c738d16ba9))


### Bug Fixes

* **agent,android,ios,web:** offer Debug logging in the Claude Code chat view ([#933](https://github.com/syrax90/mobaide/issues/933)) ([213af24](https://github.com/syrax90/mobaide/commit/213af2452bbe458eb34aa67b0cc8dc2a5cd4d81b))
* **agent,android,ios,web:** remap the retired Codex untrusted approval to on-request ([#928](https://github.com/syrax90/mobaide/issues/928)) ([eafdc4a](https://github.com/syrax90/mobaide/commit/eafdc4afd7cad2e8c1631d49e0cdf1d3b3886829))
* **agent,android,ios,web:** send the chosen effort with Ultracode on ([#927](https://github.com/syrax90/mobaide/issues/927)) ([ab6870f](https://github.com/syrax90/mobaide/commit/ab6870ff153ae80a62abc2a64c33cce837760f0a))
* **android,ios,web:** let Chat be chosen with Claude Code Mode on ([#931](https://github.com/syrax90/mobaide/issues/931)) ([96e4c53](https://github.com/syrax90/mobaide/commit/96e4c5330e38cd5292c2009400c1d6e4d5f550a9))

## [1.1.7](https://github.com/syrax90/mobaide/compare/ios-v1.1.6...ios-v1.1.7) (2026-11-20)


### Features

* **agent,android,ios,web:** offer to remove the worktree when a session stops ([#915](https://github.com/syrax90/mobaide/issues/915)) ([17a24c5](https://github.com/syrax90/mobaide/commit/17a24c553a9a9cec3720207fd4251364b8fad40d))
* **agent,android,ios,web:** scan GitHub issues and run any agent in Auto Scan ([#914](https://github.com/syrax90/mobaide/issues/914)) ([2ac31b0](https://github.com/syrax90/mobaide/commit/2ac31b0d55b0bb2ce803809c387088ca505930d2))
* **agent,android,ios,web:** support Code Mode for Claude Code, Pi and OpenCode ([#919](https://github.com/syrax90/mobaide/issues/919)) ([4e7326f](https://github.com/syrax90/mobaide/commit/4e7326f867131cb17edd0dd11c8e2d2436b7f60c))

## [1.1.6](https://github.com/syrax90/mobaide/compare/ios-v1.1.5...ios-v1.1.6) (2026-11-18)


### Features

* **agent,android,ios,web:** add "New conversation" to ACP chat sessions ([#891](https://github.com/syrax90/mobaide/issues/891)) ([42dd11b](https://github.com/syrax90/mobaide/commit/42dd11bb95d62bf7fea86eea5da366aeda498009))


### Bug Fixes

* **agent,android,ios,web:** delete worktrees and branches in background jobs ([#910](https://github.com/syrax90/mobaide/issues/910)) ([056c4aa](https://github.com/syrax90/mobaide/commit/056c4aab855ef6d7a32e0e091f8832f1fcdca5c7))
* **android,ios,web:** ask before a new conversation only when work is lost ([#911](https://github.com/syrax90/mobaide/issues/911)) ([f22a01c](https://github.com/syrax90/mobaide/commit/f22a01c263252db4870660e00afcaad2a3233db9))

## [1.1.5](https://github.com/syrax90/mobaide/compare/ios-v1.1.4...ios-v1.1.5) (2026-11-17)


### Features

* **agent,server,android,ios,web:** support Junie CLI as a managed agent ([#890](https://github.com/syrax90/mobaide/issues/890)) ([ab85eda](https://github.com/syrax90/mobaide/commit/ab85eda88db22fc10947cd1d6b99287e5c785ae0))


### Bug Fixes

* **agent,android,ios,web:** show background work in the chat header instead of "Ready" ([#887](https://github.com/syrax90/mobaide/issues/887)) ([4a221f7](https://github.com/syrax90/mobaide/commit/4a221f7eb6a70460f7e8a26846fa0484bb59e223))
* **android,ios,web:** rename "ACP session ID" to "Session ID" in session info ([#882](https://github.com/syrax90/mobaide/issues/882)) ([355379b](https://github.com/syrax90/mobaide/commit/355379b691e44162e066af6a914b0d9b0247fbe3))

## [1.1.4](https://github.com/syrax90/mobaide/compare/ios-v1.1.3...ios-v1.1.4) (2026-11-14)


### Features

* **agent,server,android,ios,web:** support Cursor CLI as a managed agent ([#878](https://github.com/syrax90/mobaide/issues/878)) ([5f6675a](https://github.com/syrax90/mobaide/commit/5f6675aa4a00b33540af54d8923524b7714be9ff))
* **agent,server,android,ios,web:** support GitHub Copilot CLI as a managed agent ([#870](https://github.com/syrax90/mobaide/issues/870)) ([bc37af4](https://github.com/syrax90/mobaide/commit/bc37af4e994114a10ce981338e208af92f94d5b9))
* **agent,server,android,ios,web:** support OpenCode sessions in the chat and the terminal ([#868](https://github.com/syrax90/mobaide/issues/868)) ([8ddd476](https://github.com/syrax90/mobaide/commit/8ddd4766010575519f134a8ed94457ce67776609))
* **agent,server,android,ios,web:** support Pi as a managed agent ([#879](https://github.com/syrax90/mobaide/issues/879)) ([fd738e2](https://github.com/syrax90/mobaide/commit/fd738e2c9866fdf9d436a17c6ade3eb84554eb43))


### Bug Fixes

* **agent,android,ios,web:** stop showing Ready while a Claude Code session still runs ([#875](https://github.com/syrax90/mobaide/issues/875)) ([26b20ec](https://github.com/syrax90/mobaide/commit/26b20ec30d327c9b7e1f3b4b44eca5b22c96448d))
* **android,ios:** hide the keyboard on a tap on the chat timeline ([#876](https://github.com/syrax90/mobaide/issues/876)) ([8d47b01](https://github.com/syrax90/mobaide/commit/8d47b01bfac8f4236d819b7f909125c6eaadbcd8))
* **android,ios:** make Session info values copyable and confirm each copy ([#877](https://github.com/syrax90/mobaide/issues/877)) ([d22e245](https://github.com/syrax90/mobaide/commit/d22e245368df822e7579faf21d1aceb0f698deab))
* **ios:** keep the sign-in code field visible above the keyboard ([#872](https://github.com/syrax90/mobaide/issues/872)) ([e4841b1](https://github.com/syrax90/mobaide/commit/e4841b14cec0046ef6f225e3185bdf79520740c8))

## [1.1.3](https://github.com/syrax90/mobaide/compare/ios-v1.1.2...ios-v1.1.3) (2026-11-11)


### Features

* **agent,android,ios,web:** sign in to Claude Code, Codex and Antigravity from the chat ([#866](https://github.com/syrax90/mobaide/issues/866)) ([8d5dec9](https://github.com/syrax90/mobaide/commit/8d5dec93dfc6f48245d0daf93328195ec360152f))

## [1.1.2](https://github.com/syrax90/mobaide/compare/ios-v1.1.1...ios-v1.1.2) (2026-11-11)


### Features

* **agent,android,ios,web:** show which sessions are working and fix missing Ready alerts ([#862](https://github.com/syrax90/mobaide/issues/862)) ([a000817](https://github.com/syrax90/mobaide/commit/a0008176762dd06595f03bacd92936670b32dc09))
* **agent,server,android,ios,web:** notifications for Codex, Antigravity, Terminal sessions and failed turns ([#858](https://github.com/syrax90/mobaide/issues/858)) ([f22e0be](https://github.com/syrax90/mobaide/commit/f22e0bee88f2d989f962bb36c41f0f55dc9f8831))
* **ios:** show the context-use percent next to the chat usage bar ([#863](https://github.com/syrax90/mobaide/issues/863)) ([db3b4c0](https://github.com/syrax90/mobaide/commit/db3b4c076712d8ff9fb9c8c07c943f5854e66e27))


### Bug Fixes

* **agent,web,android,ios:** keep older messages in long ACP chats ([#859](https://github.com/syrax90/mobaide/issues/859)) ([fa672bb](https://github.com/syrax90/mobaide/commit/fa672bb16c20ee2848cce290e322fa88e9a07a41))

## [1.1.1](https://github.com/syrax90/mobaide/compare/ios-v1.1.0...ios-v1.1.1) (2026-11-10)


### Features

* **android,ios,web:** remove the external-sessions notice ([#855](https://github.com/syrax90/mobaide/issues/855)) ([d947831](https://github.com/syrax90/mobaide/commit/d94783134bfec76bb5ee32ffd0c7a7418d4d8911))

## [1.1.0](https://github.com/syrax90/mobaide/compare/ios-v1.0.20...ios-v1.1.0) (2026-11-10)


### Features

* **agent,web,android,ios:** ACP chat sessions for Claude Code and Antigravity ([#849](https://github.com/syrax90/mobaide/issues/849)) ([535ada1](https://github.com/syrax90/mobaide/commit/535ada1555cd5e187122a27acb9038327b46d98a))


### Miscellaneous Chores

* **ios:** cut the next iOS release as 1.1.0 ([#854](https://github.com/syrax90/mobaide/issues/854)) ([8a45b6d](https://github.com/syrax90/mobaide/commit/8a45b6d00898e2a8daa1b94917ecceaabec8b4c6))

## [1.0.20](https://github.com/syrax90/mobaide/compare/ios-v1.0.19...ios-v1.0.20) (2026-11-09)


### Features

* choose the base branch of a new session's worktree ([#845](https://github.com/syrax90/mobaide/issues/845)) ([ac39a0a](https://github.com/syrax90/mobaide/commit/ac39a0a38e4457945adb7e4a524a540e5abbf11a))

## [1.0.19](https://github.com/syrax90/mobaide/compare/ios-v1.0.18...ios-v1.0.19) (2026-11-08)


### Features

* **agent,web,android,ios,server:** AI cleanup of dictated text ([#835](https://github.com/syrax90/mobaide/issues/835)) ([596856d](https://github.com/syrax90/mobaide/commit/596856d50924c51145047a58f6e2f97e3d3a2306))
* **git:** allow checkout while sessions use the project folder ([#828](https://github.com/syrax90/mobaide/issues/828)) ([b9311a6](https://github.com/syrax90/mobaide/commit/b9311a6d8bd1eb266856f4b5999b0809fc2b77a1))

## [1.0.18](https://github.com/syrax90/claude_mobile/compare/ios-v1.0.17...ios-v1.0.18) (2026-11-05)


### Bug Fixes

* **server:** throttle password sign-in and require 8+ char passwords ([c40f660](https://github.com/syrax90/claude_mobile/commit/c40f6604595d8063a1b13da2a9410ceac3941c59))
* **server:** throttle password sign-in and require 8+ char passwords ([03773e0](https://github.com/syrax90/claude_mobile/commit/03773e0b42f4ad7044fdcc278efec169682f4268))
* **server:** validate register email and rate limit verification mail ([4f79a5c](https://github.com/syrax90/claude_mobile/commit/4f79a5c5f152c3eea19c63ce11d207ea303c938b))
* **server:** validate register email and rate limit verification mail ([b9eee0b](https://github.com/syrax90/claude_mobile/commit/b9eee0b41298a8359e7f07978ba21eb5ef02af4d))
