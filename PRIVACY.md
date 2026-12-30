# PhotoBrain privacy policy

Last changed: 30 December 2026

**Your photos never leave your PC.** PhotoBrain has no account, no advertising and no usage statistics. This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

## What PhotoBrain looks at

Only the photos and videos in the folder you choose: the picture itself, and the date, size and name of the file. It looks for sharpness, light, repeats, faces, open eyes and smiles.

Faces are only compared if you use "My family". PhotoBrain then turns each face into a row of numbers, to find the same person in other photos. That happens on your PC, and only you see the result.

## What it keeps, and where

| What | Where |
|------|-------|
| What a scan found (including the numbers for faces), your choices, small copies of the pictures, and a log of moved files | A folder named `.photobrain` inside the photo folder you chose |
| The people you named, with the numbers for their faces | `%LOCALAPPDATA%\PhotoBrain\people.db`, on your PC only |
| Settings, such as the window size and the last folder | Your Windows user settings (registry) |

If you installed PhotoBrain from the Microsoft Store, Windows keeps the people and the settings in the app's own private storage instead, on the same PC.

These files are not encrypted by PhotoBrain. Anybody who can open your Windows account, or a photo folder you share or upload, can also open what is stored there. If your photo folder is in OneDrive or a similar service, that service also copies the `.photobrain` folder.

## Who gets it

Nobody. The developer receives nothing. MediaPipe, the part that finds faces, has a built-in usage report to Google; PhotoBrain blocks it.

If you run PhotoBrain from its source code and the two files that find faces are missing, it fetches them once from Google. The packaged program contains them and never does this.

## How to delete it

- **The people you named:** People → **Forget everyone…**
- **What a scan found:** delete the `.photobrain` folder inside your photo folder. Your photos stay.
- **Everything else:** delete the folder `%LOCALAPPDATA%\PhotoBrain`. If you installed PhotoBrain from the Microsoft Store, uninstalling it does this for you.

## Questions

Open an issue at <https://github.com/vishwakarmanitin-21/photo-brain/issues>. Please don't attach private photos: issues are public.
