# CLAUDE.md — mac-do

## 1. このプロジェクトは何か

MacBook(macOS)のアプリを、アクセシビリティ(AX)API で要素を列挙し、CGEvent でクリック・キー入力して操作する道具。人が打つ自然言語の単発クリック(`mac-do "…"`)と、ato(atoTerminal)が Computer Use の部品として呼ぶ JSON の口(`mac-do driver …`)の 2 つの入口を持つ。仕組みの説明は README.md。

## 2. 入口(どこに何があるか)

- `mac_do.py`: 自然言語の単発クリック(chakuho で要素を選ぶ)。`driver` の時は `mac_do_driver.main` へ渡す
- `mac_do_driver.py`: ato から呼ぶ口(apps・list・capture・click・type・key)。拒否のアプリ・前面の確認・操作のロックもここ
- 起動: `~/bin/mac-do`(この repo の `.venv` の python で `mac_do.py` を叩く)
- ato 側の呼び方と柵の設計: taku-me/atoTerminal の `dev/designs/7467-macos-computer-use-design.md`

## 3. 試験の流し方

```bash
.venv/bin/python -m pytest tests/ -q
```

試験は AX・CGEvent を叩かない純粋な関数(名前の照らし方・キーの組み合わせの読み方)だけ。実機の確認は README.md の「ato から呼ぶ口(driver)」の節のコマンドを、TextEdit を開いて流す。

## 4. 本番の場所と配備

本番は MacBook の `/Volumes/NVME202502/projects/mac-do`(この repo の checkout)。`~/bin/mac-do` がそこの `.venv` を叩く。main を pull すれば反映される(常駐は無い)。

## 5. 作業の進め方

- 変更は作業の枝で行い、PR で main へ入れる
- driver の JSON の形・終了コードを変える時は、ato の `ato/computer_use.py` と設計書 §5.5.1 を同じ時に直す(ato と取り決めで繋がっているため)
- 実機の検証は TextEdit で行う(ユーザーの画面の前面を奪うので、操作は最小に)

## 6. やってはいけないこと(この repo 固有)

- 拒否のアプリ(`BLOCKED_APPS`・`BLOCKED_BUNDLE_IDS`)を減らさない(端末・エディタに打つと ato の柵の外でシェルに届く)
- AXValue の直接の書き込みで文字を入れない(Electron で偽の成功になる)
- 画像のピクセル座標を押す口を作らない(座標は AX から取る)

## 7. ほかの決まりへの導き

- 全体の決まり: `~/.claude/rules/`(fleet-skills の `rules/`)
- ato の Computer Use の柵(確認・画面を見た後の止め)は ato 側(`ato/guarded_executor.py`)にある

## 8. 困った時

- `list` の要素が 0 件: 起動した端末(責任プロセス)に「アクセシビリティ」の権限が無い。システム設定で許可する(コマンドでは付けられない)
- `capture` の画像が真っ黒: 「画面収録」の権限が無い
- `capture` が `no_volume`(終了コード 9): 外付け SSD(`/Volumes/NVME202502`)が未マウント。保存先は `CAPTURE_DIR` の 1 か所に固定で、変える口は無い(正典は `~/.claude/skills/app-capture/scripts/app_capture.sh` の OUT。2 つを同じ値に保つ)
- click・type・key が `not_frontmost`: 別のアプリ(Claude など)が前面を取った。対象を前面にして撮り直す
