---
title: "Apps Scriptの6分制限を越えて取り込みを続ける — 強制終了を176通りの位置で起こして、再開の穴を探す"
emoji: "⏱️"
type: "tech"
topics: ["googleappsscript", "gas", "spreadsheet", "javascript"]
published: false
publish_queue: true
---

## はじめに

Google Apps Script（以下 GAS）の6分制限は、「時間を見て自分で止まり、位置を保存し、1回きりのトリガーで続きから動かす」と越えられます。ただし、よくある書き方では、強制終了された瞬間に再開の予約が消えて、黙って止まる場所が残ります。順序を入れ替えて「先に次を予約する」形にすると、モックでの試験では、取り込みが完了しない打ち切り位置が8か所から4か所に減りました。

この記事では、ページ単位でAPIからデータを取り、シートに書き込む処理を題材にします。GAS の実環境ではなく、**Node.js 上に作った簡易モックで強制終了を起こして確かめた結果**です。実環境の所要時間やトリガーの遅れは測っていません。

参照した公式ドキュメント:

- 上限の一覧: https://developers.google.com/apps-script/guides/services/quotas
- トリガーの `after()`: https://developers.google.com/apps-script/reference/script/clock-trigger-builder
- ロック: https://developers.google.com/apps-script/reference/lock/lock
- `setValues()`: https://developers.google.com/apps-script/reference/spreadsheet/range
- `flush()`: https://developers.google.com/apps-script/reference/spreadsheet/spreadsheet-app

## 効いてくる上限

2026年12月に確認した値です。予告なく変わることがあると書かれています。

| 項目 | 無料アカウント | Google Workspace |
|---|---|---|
| 1回の実行時間 | 6分 | 6分 |
| トリガーの合計実行時間 | 90分/日 | 6時間/日 |
| トリガーの数 | 20（ユーザー・スクリプトごと） | 同じ |
| プロパティの値1件 | 9KB | 同じ |

分割しても、1日の合計は増えません。1回4.5分で刻むと、無料アカウントでは1日20回ほどで90分に届きます。合計がこれを超える処理は、分割ではなく実行場所を変える話になります。

また、プロパティは1件9KBなので、取得済みのデータそのものは置けません。保存するのは「次のページ番号」と「書き込み済みの行数」だけにします。

## 最初に書いた形と、見つかった穴

最初の版は、次の順序でした。

1. 再開用トリガーを全部消し、新しく作る
2. 4.5分までページを取り込み、1ページごとに位置を保存する
3. 最後のページまで来たら、トリガーと状態を消してから、本番シートへ反映する

1ページ5秒の設定で正常に動かすと、200ページを4回の実行で取り込めます。次に、40ページ・1ページ20秒の設定に変えました。モックの中で、ページの取得、シートへの書き込みと確定、本番への反映、プロパティとトリガーの操作に順に番号を振り、N番目の操作の直前で実行を打ち切る試験を、すべてのNで繰り返しています（最初の `clearContents()` は対象外です）。

171か所のうち、8か所で取り込みが完了しませんでした。

| 打ち切った位置 | 起きたこと | か所 |
|---|---|---|
| 開始直後 | 状態の保存前、または最初の予約の前に終わる | 2 |
| 「消してから作る」の間 | 古い予約を消し、新しい予約を作る前に終わる。次が来ない | 2 |
| 再開した直後 | 発火済みのトリガーは使い切りで、次の予約をまだ作っていない | 2 |
| 最後の片付け | 予約や状態を消したあと、本番シートに反映する前に終わる | 2 |

2つ目と4つ目は、順序だけの問題です。2つ目は取り込みの途中で次の実行が来なくなり、4つ目はデータを取り終えているのに、本番シートへ反映されないまま終わります。

もう1つ、別の試験で問題が出ました。1ページの取得に7分かかる設定にすると、同じページで強制終了と再開を繰り返し、モックの上限の500回まで止まりませんでした。実環境なら、1日の合計実行時間を使い切るまで空回りする動きです。

## 直した版

変えたのは次の3点です。

- 予約は「先に作り、後で古いものを消す」
- 片付け（状態とトリガーの削除）は、本番シートへの反映が終わってから
- 1ページも進まない実行が3回続いたら、例外を投げて中止する

```javascript
const RESUME = 'resumeImport';
const STATE = 'IMPORT_STATE';
const BUDGET_MS = 4.5 * 60 * 1000;   // 自分で止まる時間
const SAFETY_MS = 7 * 60 * 1000;     // 強制終了に備えた再開
const PAGE_SIZE = 500;
const MAX_STALLS = 3;                // 1ページも進まない実行の許容回数

// 毎日のトリガーにはこちらを登録する
function startImport() {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty(STATE)) {
    throw new Error('前回の取り込みが終わっていません');
  }
  stagingSheet_().clearContents();
  scheduleResume_(SAFETY_MS);        // 状態より先に「次」を予約する
  props.setProperty(STATE, JSON.stringify({ page: 0, rows: 0, stalls: 0 }));
  resumeImport();
}

function resumeImport() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;   // 別の実行が進めている
  try {
    const props = PropertiesService.getScriptProperties();
    const raw = props.getProperty(STATE);
    if (!raw) { clearResume_(); return; }

    scheduleResume_(SAFETY_MS);      // 先に「次」を予約しておく
    const state = JSON.parse(raw);
    if (state.stalls >= MAX_STALLS) {
      finish_(props);
      throw new Error(`page ${state.page} で進まないため中止しました`);
    }
    state.stalls += 1;               // 1ページ進んだら 0 に戻す
    props.setProperty(STATE, JSON.stringify(state));
    const startedAt = Date.now();

    while (Date.now() - startedAt < BUDGET_MS) {
      const res = fetchPage_(state.page, PAGE_SIZE); // { rows, total, hasNext }
      if (res.rows.length > 0) {
        stagingSheet_()
          .getRange(state.rows + 1, 1, res.rows.length, res.rows[0].length)
          .setValues(res.rows);
        SpreadsheetApp.flush();      // 書き込みを確定させてから
      }
      state.page += 1;
      state.rows += res.rows.length;
      state.stalls = 0;
      props.setProperty(STATE, JSON.stringify(state)); // 位置を進める

      if (!res.hasNext) {
        if (state.rows !== res.total) {
          finish_(props);
          throw new Error(`件数不一致: 取込 ${state.rows} / 取得元 ${res.total}`);
        }
        publish_();                  // 作業用シート → 本番シート
        finish_(props);              // 片付けは最後
        return;
      }
    }
    scheduleResume_(60 * 1000);      // 時間切れ。約1分後に続きから
  } finally {
    lock.releaseLock();
  }
}

function scheduleResume_(ms) {
  const old = resumeTriggers_();
  ScriptApp.newTrigger(RESUME).timeBased().after(ms).create(); // 先に作る
  old.forEach((t) => ScriptApp.deleteTrigger(t));              // 後で消す
}

function finish_(props) {
  props.deleteProperty(STATE);
  clearResume_();
}

function clearResume_() {
  resumeTriggers_().forEach((t) => ScriptApp.deleteTrigger(t));
}

function resumeTriggers_() {
  return ScriptApp.getProjectTriggers()
    .filter((t) => t.getHandlerFunction() === RESUME);
}
```

`fetchPage_`、`stagingSheet_`、`publish_` は、取得元とシートに合わせて自分で用意する関数です。`publish_` は再開時に2回呼ばれることがあるので、追記ではなく全体を置き換える作りにします。`total` を返さないAPIなら、件数の照合は別の方法が要ります。`stagingSheet_` が返すシートは、取り込む件数より多い行を先に用意しておいてください。シートの最終行を越えた範囲への書き込みがどう扱われるかは、公式リファレンスで確認できていません。

### 書き込みを二重にしない

ページを書いた直後、位置を保存する前に終わると、次の実行は同じページをもう一度取ります。`appendRow` のような追記だと、ここで行が二重になります。上のコードは書き込み先の行を `state.rows + 1` で決めているので、同じ場所に同じ内容を上書きするだけで済みます。

前提は、取り込み中にページの中身が動かないことです。注文が増え続けるAPIなら、終了時刻を開始時点で固定するなど、対象の範囲を先に決めてください。

`setValues` のあとに `SpreadsheetApp.flush()` を呼んでいるのは、変更がまとめて後回しにされることがあるためです。書き込みを確定させてから、位置を進めます。

なお、公式リファレンスには、`setValues` に渡した値が `=` で始まると数式として解釈されると書かれています。外部から来た文字列をそのまま入れる場合は、先に確認しておくと安全です。

### ロックを取ってからトリガーを触る

`after()` は「最短でこの時間のあと」という指定で、実際の時刻はずれることがあります。手動実行と重なる可能性もあるので、`getScriptLock()` で同時に1つしか進まないようにしました。ロックが取れなかった実行は、トリガーに触らずに終わります。先に触ると、動いている側の予約を消してしまいます。

ただし、上の `startImport` はロックの外でシートの消去と予約をしています。毎日のトリガーと手動実行が同時に始まる場合までは防げないので、`startImport` を手で動かすときは時間をずらしてください。

## 直した版の結果

同じ条件の試験を176か所（操作が少し増えています）で繰り返すと、完了しなかったのは4か所でした。

| 打ち切った位置 | か所 | 残る状態 |
|---|---|---|
| 開始直後、状態を保存する前 | 2 | 状態が無いので、翌日の実行はそのまま始まる。当日分は手で実行する |
| 再開した直後、次の予約を作る前 | 2 | 状態が残るので、翌日以降の `startImport` は例外で止まり続ける。`resumeImport` を手で1回実行すると、続きから再開できる |

この4か所は、1回きりのトリガーをつなぐ方式では残ります。6分の強制終了は開始直後には起きにくいものの、ゼロにはできません。気になる場合は、1回きりのトリガーをやめて、`resumeImport` を10分ごとなどの定期トリガーで動かし続ける方法があります。状態が無ければすぐ終わるだけなので、予約が途切れません。その場合は、`clearResume_` と `scheduleResume_` が定期トリガーまで消さないように、定期トリガーで呼ぶ関数の名前を分けてください。

そのほかの結果は次のとおりです。

- 1ページ5秒で200ページ: 4回の実行、モック上の経過は約21分で完了
- 1ページ100秒で20ページ: 7回の実行で完了
- 1ページ7分: 3回進まなかったあと、4回目の実行で中止
- 取得元の件数と合わない: 本番シートに反映せず、例外で終了

## モックの範囲

確かめたのは、処理の順序と再開の論理だけです。次の点は確かめていません。

- 実際の GAS で、強制終了がどのタイミングで起きるか
- 発火済みの1回きりのトリガーが、`getProjectTriggers()` に残るかどうか（モックでは消えるものとして扱った）
- ロックの競合（モックでは常に取れるものとして扱った）
- シートの行数の上限（モックのシートは配列）
- API側の呼び出し制限やエラー

自動起動した処理が失敗すると、画面には何も出ず、[メールで通知されます](https://developers.google.com/apps-script/guides/triggers/installable)。例外を握りつぶさずに投げておくと、この通知に乗ります。

## 分割しても続けられないとき

分割は、1回の6分を避ける方法です。1日の合計時間、直せる人の数、突合のルールの複雑さは変わりません。技術ではなく運用の面から、どこまでスプレッドシートで続けるかを考える材料は、自サイトの[売上の集計を内製・ツール・外注のどれにするか](https://logical-web.jp/blog/ec-sales-aggregation-3year-cost-inhouse-tool-outsource/)に書いています。
