# Demo video script (2 to 3 minutes)

For the live demo, **https://18-197-196-24.sslip.io**. The video at the top of the README
(recorded on 21 Dec 2026, its README scenes on 28 Dec) follows these steps with captions instead
of a voice-over; the lines below can be read as a voice-over for a new recording. Everything
shown is simulated; no real personal data.

**Before recording**

- A fresh browser window, zoom 125%, no other tabs or bookmarks visible, notifications off.
- Open the README on GitHub in a second tab, scrolled to "Final results".
- Windows: Win+Alt+R starts and stops recording with the Xbox Game Bar (or OBS Studio).
- If the demo is busy ("please try again"), wait a minute: the model account allows 20 calls a
  minute for everybody together.
- Upload unlisted on YouTube (or as a GitHub release file) and link it at the top of the
  README.

| Time | Screen | Say |
|---|---|---|
| 0:00 | The README's first lines | "Drive Memory is a long-term memory for an in-car assistant. It learns a driver's preferences from chat, car signals and the calendar, keeps them up to date, and really forgets them when asked. Every claim is measured on simulated drivers whose true preferences are known." |
| 0:18 | The demo page; click *Example driver* | "This is the live demo on AWS in Frankfurt, with Amazon Nova Lite. The example driver has eight weeks of simulated drives, chats and calendar entries behind it." |
| 0:30 | Type "What do you know about me?" | "Every reply shows how the message was routed, how many model calls it took, what it cost and how long it took." Point at the route label, the calls and the cost. |
| 0:45 | Click the suggested Munich trip | "For a trip, a second agent, the trip planner, gets only the memories it needs, here the diet and the favourite cuisine. Car and calendar habits never leave the car: code checks that, not the model." Point at "sent to the planner" and the started navigation. |
| 1:05 | Type "From now on I prefer jazz in the car." | "When a preference changes, the new one becomes current and the old one is kept as history." Tick "Show old versions" in the side panel: folk and classical, with their dates. |
| 1:20 | Type "My brother always plays techno." | "Something about another person is not saved as the driver's preference." Point at "not saved". |
| 1:30 | Ask it to forget the favourite cuisine; open the deletion log | "Forgetting really deletes: the memory and the messages it was learned from. The log shows when and how much was deleted, never what." |
| 1:45 | The README, "Final results" | "The numbers come from 30 test drivers that were never used for tuning. It saved 92 percent of the current facts correctly, and 193 of its 195 memories are true. It answered 79 percent of the questions right, against 66 percent with the whole history in the prompt, at a quarter of the prompt size. The partner's name was never sent to the planner in 180 trips." |
| 2:07 | The README, "LongMemEval" | "On LongMemEval, a public benchmark of long chats, it did not win: 24 of 100 right, against 30 with the whole history in the prompt, though with a seventh of the prompt. It still needs a search step, and that is what I would build next." |
| 2:25 | The README, "Attacks" | "I also attacked it. Two attacks worked: one chat message deleted all of a driver's memories, and a planner's summary once sent the car to the wrong city. Both are now stopped in code, not by the prompt, and after the fixes neither got through." |
| 2:42 | The architecture sketch in the README | "It runs on one small AWS server with no stored access keys, for an estimated 38 cents a day before tax, plus model calls. The code and every result file are on GitHub." |
| 2:55 | The repository page | End. |

The spoken numbers are the measured ones from the README (20 and 21 Dec 2026, memories counted
again on 28 Dec). The times assume about 150 words a minute; if a reply of the demo takes long,
cut the waiting in the video.
