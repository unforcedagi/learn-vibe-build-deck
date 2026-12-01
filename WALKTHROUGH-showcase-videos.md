# Walkthrough: showcase videos on each student's account page

What's judged: each student, signed in, finds the recording of their own showcase talk under their
gift film, titled with the night; nobody else can load it; Aaron sees it on the roster and the
student page.

Screenshots are from this branch over the fixture class (E2E One, E2E Two, E2E Empty, invented)
with generated test-pattern videos; no real student appears.

Run it:

```sh
ffmpeg -f lavfi -i testsrc2=size=1280x720:rate=30:duration=20 -f lavfi -i sine=duration=20 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart gift.mp4
ffmpeg -f lavfi -i smptebars=size=1280x720:rate=30:duration=40 -f lavfi -i sine=frequency=660:duration=40 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart showcase.mp4
PLAYWRIGHT=<path>/node_modules/playwright node tools/e2e_gift.mjs gift.mp4 <shots> --showcase showcase.mp4
```

1. **The account page** (`walkthrough/showcase-videos/06-account-showcase.png`)
   "Under the gift film, each student now finds their own showcase talk, titled with the night: Your showcase, Nov 30."
2. **It plays and seeks** (same screen; the e2e plays it and jumps to 60 %)
   "It plays on the page and seeks, so a ten-minute talk loads only what they watch."
3. **On a phone** (`07-phone-showcase.png`)
   "On a phone it fits the screen, right under the gift."
4. **Private to them** (no screen: the e2e checks it)
   "A classmate sees no showcase box, and opening the first student's video directly is refused. Signed out, too."
5. **The instructor view** (`09-instructor-roster.png`, `08-instructor-student-showcase.png`)
   "Aaron gets a Showcase link on each roster row that has one, and the video on the student page under the gift."
