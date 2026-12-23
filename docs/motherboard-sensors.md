# マザーボードのファンと温度のセンサー（Linux） / Motherboard fan and temperature sensors

[English](#english) は下にあります。Mac ではこの設定は要りません（ファンの操作は macOS が受け持ちます）。

CPU ファン・ケースファン・基板の温度は Super-I/O というチップが持っています。Linux は、そのチップ用のドライバを読み込むまで値を読めません。ドライバが無い間、画面に出るのは電源と GPU のファンだけで、CPU ファンは N/A になります。0 回転なのではなく、値が取れていないという意味です。

## 1. チップを調べて、ドライバを読み込む

```bash
sudo sensors-detect --auto      # チップを見分け、必要なモジュールの名前を出す
sudo modprobe nct6775           # Nuvoton NCT67xx。AMD・Intel のデスクトップ基板の多くはこれ
sensors                         # nct67xx の節が増えていれば成功
```

再起動しても残すには `echo nct6775 | sudo tee /etc/modules-load.d/nct6775.conf` を実行します。

## 2. `sensors` に何も増えないとき

モジュールは読み込まれたのに、チップにつながっていません。ACPI がチップの I/O ポートを先に確保しているため、ドライバが争わずに引き下がった状態です。`lsmod` では使用数 0 で並び、`/sys/class/hwmon` にも新しい項目は出ません。先へ進むには、カーネルの引数を足して再起動します。

```bash
# GRUB_CMDLINE_LINUX_DEFAULT に acpi_enforce_resources=lax を足す
sudo nano /etc/default/grub && sudo update-grub && sudo reboot
```

ACPI も使うレジスタに、ドライバが触れることを許す設定です。よく使われる対処で、ふつうは害がありません。ただし 2 つが同じチップを取り合う可能性は本当にあるので、AONEXIS は自動では行いません。使うかどうかは自分で決めてください。ASRock X870 Taichi Creator では、読み込めてもつながらず、この設定が必要でした。

## 3. どれを CPU ファンと呼ぶか

AONEXIS が CPU ファンとして表示するのは、名前でそう分かるときだけです。ドライバの `fanN_label` か、`/etc/sensors.d` に書いて `sensors -j` に出る名前を見ます。番号では決めません。`fan1` が CPU ファンというのは慣習にすぎず、従うとケースファンやポンプを CPU ファンとして出してしまいます。

## English

The CPU fan, the case fans and the board's temperature sensors live on a Super-I/O chip, and Linux does not read them unless a driver for
that chip is loaded. Without one the dashboard shows the PSU and GPU fans only, and the CPU fan reads N/A — the figure is unavailable, not zero.
None of this applies to a Mac.

Find out which chip you have, then load its driver:

```bash
sudo sensors-detect --auto      # identifies the chip and names the module
sudo modprobe nct6775           # Nuvoton NCT67xx — most AMD/Intel desktop boards
sensors                         # a new nct67xx section means it worked
```

Make it survive a reboot with `echo nct6775 | sudo tee /etc/modules-load.d/nct6775.conf`.

**If `sensors` shows nothing new,** the module loaded but did not attach: ACPI has claimed the chip's I/O ports and the driver steps aside
rather than fight it. `lsmod` shows the module with a use count of 0 and no new entry appears under `/sys/class/hwmon`. Getting past that
needs a kernel parameter and a reboot:

```bash
# add acpi_enforce_resources=lax to GRUB_CMDLINE_LINUX_DEFAULT
sudo nano /etc/default/grub && sudo update-grub && sudo reboot
```

That lets the driver touch registers ACPI also claims. It is the standard remedy and normally harmless, but the two really can contend for
the same chip, so it is your call rather than something AONEXIS does for you. Observed on an ASRock X870 Taichi Creator: the module loads,
does not attach, and needs this.

**Naming.** AONEXIS reports a fan as the CPU fan only when something names it one — `fanN_label` from the driver, or a label from
`/etc/sensors.d` that `sensors -j` picks up. It will not take a fan by number: `fan1` being the CPU fan is a convention, and following it
reports a case fan or a pump as the CPU's.
