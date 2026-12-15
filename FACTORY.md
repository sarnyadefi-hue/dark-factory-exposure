# Factory

Partial entry, stages 1 and 2 of four, submitted honestly as such.

Tiga kursi di BAND, semua harness Gemini CLI, model gemini-3.5-flash-lite,
provider Google Gemini API free tier, tiga kunci di project terpisah dirotasi
per spawn kursi.

- Arsitek: memecah tugas, menulis kontrak dan rencana, menjaga ruang lingkup,
  tidak menulis kode fitur, melaporkan akhir tahap dengan revisi commit.
- Pembangun: implementasi sesuai kontrak, bukti jalan tiap langkah.
- Peninjau: verifikasi independen, menyerang hasil seperti juri, menyatakan
  siap atau belum berdasarkan bukti.

Mandat generik ada di mandates/. Handoff antar kursi memakai @handle dan
memuat tugas lengkap; implementer memposting revisi commit; reviewer
memverifikasi independen sebelum koordinator menyatakan tahap selesai.

## Yang terbukti jalan

- Pacing proxy lokal (token bucket 190k token input/menit per kunci, retry
  internal 429/503) menahan loop kursi di bawah batas free tier 250k
  token input/menit. Tanpa pacing, satu kursi menabrak batas dalam semenit;
  model flash mati di kuota harian 20 request sesudah sekitar 9 menit.
- Delegasi penuh dan verifikasi independen terjadi di room; stage 1 dan
  stage 2 selesai dan terverifikasi Peninjau di run kedelapan.

## Kendala jujur (infrastruktur, bukan factory)

- VM kecil (memori efektif jauh di bawah nominal), reboot berulang
  (12:29, 14:49, 16:45 WIB 15 Des 2026), stack BAND mati berulang dan
  turn kursi yang mati tidak resume sesudah restart. Delapan run dicoba;
  stage 3 belum pernah selesai karena kematian stack, bukan karena kursi
  menolak atau gagal memahami spec.
- Cacat run kedelapan: deliverable stage 1 mendarat dan tercommit di repo
  run lama (result-run7, commit e3e3090bad52954494713854bea482f33d3685a8),
  folder stage-1 di result-run8 kosong. Stage 2 tercommit benar di
  result-run8 (143aadaf88590af5629096998289d426c986282d). Draf packaging
  ini menyalin stage-1 dari result-run7 dan stage-2 dari result-run8 apa
  adanya, tanpa mengubah kode kursi.
- Biaya model: 0 dolar, free tier. Waktu: run kedelapan dispatch stage 1
  15:07 WIB, stage 1 selesai 15:34, stage 2 selesai 16:40, stage 3 macet
  sesudah reboot 16:45 dan flapping stack.
- usage.json belum dibuat: harness usage hanya membaca log Claude Code dan
  Codex, kursi Gemini CLI tidak masuk; pemakaian dilaporkan manual di sini.
  Token konteks kursi teramati puluhan sampai sekitar 135k per kursi.

## Usage (manual, estimates marked)

- Model gemini-3.5-flash-lite, harness Gemini CLI, provider Google
  Gemini API free tier. Spend 0 USD.
- Submitted run window 2026-12-15 15:07 to about 17:00 WIB:
  an estimated 322 model requests and about 22.7M estimated input
  tokens, summed from our pacing proxy log. Estimate, not billing.
- Seat context observed in the room: tens of thousands up to about
  135k tokens per seat.

## What another team needs to stand this up

Three BAND seats with the mandates in mandates/, a Gemini CLI install
per seat, free-tier API keys (one project per key), and a pacing proxy
or equivalent rate limiter in front of the model API: free-tier
250k input tokens/minute is below one seat's natural loop rate, and
without pacing every turn dies on quota within a minute. Give the
factory a machine with real memory headroom; ours did not have it, and
that, not the seats, is why this entry stops at stage 2.
