# Microsoft Store listing (ADOPT-02, ADOPT-04)

Text for Partner Center, English (United States). Approved by Nitin on 30 December 2026 and entered in the Store draft.
Every sentence must be true of the version handed in: check it again when a feature changes.

| Field | Value |
|---|---|
| Product name | PhotoBrain Desktop |
| Category | Photo & video |
| Price | Free |
| Privacy policy | https://github.com/vishwakarmanitin-21/photo-brain/blob/main/PRIVACY.md |
| Website | https://github.com/vishwakarmanitin-21/photo-brain |
| Support | https://github.com/vishwakarmanitin-21/photo-brain/issues |
| Audience | Everybody, since version 1.0.1 (handed in on 31 December 2026). Version 1.0.0 was private; that choice is gone now |

## Short description

Finds the photos worth keeping in a big folder and sets the rest aside. You check the result once, and nothing moves before you accept. Everything stays on your PC.

## Description

Hundreds of photos from one trip, five nearly the same of every moment, and no evening to go through them all?

PhotoBrain does the sorting for you. Choose a folder, and it looks at every photo and video in it: focus, light, faces, closed eyes and repeats. Then it shows you what it would keep and what it would set aside. You change only what looks wrong, and accept.

YOU HAVE THE LAST WORD
Similar shots stand side by side, with the kept one in green. One click keeps another one instead. When it is close, PhotoBrain asks you to look at that moment first. Compare shots large and zoom into the same spot in all of them at once.

NOTHING IS LOST
Sorting only moves files into folders: the good ones into one, the rest into another. Nothing is deleted, and one click puts every photo back. PhotoBrain never changes your pictures.

YOUR PHOTOS STAY YOURS
There is no account, no upload and no advertising. PhotoBrain works without an internet connection. Name your family if you like, and it keeps just the photos they are in. That also happens only on your PC.

GOOD TO KNOW
PhotoBrain judges focus, light, open eyes and smiles. It does not judge beauty or what a photo means to you, which is why you do the final check. It is made for folders on your PC. Photos that are only online, in OneDrive for example, are downloaded first; it tells you how many and how large they are.

## Features

- Picks the best of similar shots and says why
- Finds exact copies, also of videos
- Notices closed eyes, blur, blank shots, and photos that are too dark or too bright
- Lists screenshots, documents and forwarded graphics on their own
- My family: keeps just the photos of the people you name
- Compare shots side by side, with zoom that follows in every photo
- Everybody's face enlarged, shot under shot, to see who blinked
- Keep a number you choose, for example the best 200
- Put every photo back with one click
- Light, dark and contrast themes, keyboard and screen reader
- Works offline: nothing is uploaded

## Search terms

photo cleaner, duplicate photos, similar photos, sort photos, best photos, photo organizer

## Pictures

In `docs/store/`, 2880 x 1620 (the start screen 1600 x 900).

| File | Caption |
|---|---|
| `1_similar_shots.png` | Similar shots side by side. Green is kept, one click changes it. |
| `2_compare.png` | Compare large: zoom into the same spot in every shot. |
| `3_kept.png` | Everything it would keep, before anything moves. |
| `4_start.png` | Choose a folder and start. |

Real screens of the program with holiday photos in which nobody can be recognised.
The start screen shows the version number: take it again with every version.

## Answers in the forms

| Question | Answer | Why |
|---|---|---|
| Uses personal information | Yes | It looks at faces, though only on the PC |
| Windows may back up the app's data to OneDrive | **No** (the form's default is yes) | The saved people hold numbers of their faces, which must stay on the PC |
| Tested to meet accessibility guidelines | No | Not tested against a named guideline |
| Creates content with AI | No | It only sorts photos |
| Age rating (IARC) | All nine questions No: suitable for all ages, 3+ | No content, sharing, sales or location. Answer again if that changes |
| Phone and address | Empty | Optional, and shown to everybody |

## Submission options: why runFullTrust

PhotoBrain is a classic desktop program (Python and Qt) packaged as MSIX. It needs runFullTrust to run as a normal desktop process, to read the photo folder the user chooses, and to move photos into subfolders of it when the user accepts. It does not ask for administrator rights, installs no services or drivers, and does not start with Windows.

## Notes for certification

No account is needed. Choose any folder with a few photos, select "Find my best photos", then "Accept and sort". "More", then "Put photos back", undoes it. The program works offline.
