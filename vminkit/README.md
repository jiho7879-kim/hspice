# vminkit — 범용 SRAM Vmin 예측 툴

논문에서 검증한 구조(9D 입력 + Vop, exact GP + physics layer)에 assist 평가용 10번째 축
`wl_ratio`(VWL / VDDA)를 더한 것을 노드에 상관없이 쓰도록 만든 툴이다.
설치 없이 `.py` 를 직접 실행한다. Python 3.8 기준.

각 스크립트는 `work_dir/<단계>/` 에 결과와 리포트를 남기고 멈춘다.
리포트를 보고 한 단계씩 진행하거나, 통합 메뉴에서 한번에 진행한다.

## 가장 쉬운 사용법: 통합 메뉴

```bash
cd /내/작업/폴더                               # 결과는 항상 현재 폴더의 work/ 아래에 생긴다
python /공용/vminkit/start.py                 # 대상을 고르고, 번호로 단계를 고른다
python /공용/vminkit/start.py --config 8nm/HD/LPP_v1.1 8nm/HC/LPP_v1.1     # 바로 지정 (여러 cell 가능)
python /공용/vminkit/start.py --config my_node.json                        # 예전 JSON 설정도 그대로
```

```
8nm/HD/LPP_v1.1
  1. ✓ 덱 생성
  2. ✓ 시뮬레이션
  3. ✗ 결과 추출 (write 실패)
  4. ○ 학습
  5. ○ 검증
  6. GUI 실행
  ...
번호 [Enter = 3번부터 끝까지 한번에]:
```

- **Enter**: 할 일 목록을 보여 주고, 확인하면 안 끝난 단계부터 끝까지 실행한다. 실패하면 거기서 서고, 다시 Enter 를 누르면 이어 간다.
- **번호**: 그 단계만. 들어가면 read / write / corner 항목이 모두 있고, Enter 는 안 끝난 것만, 번호는 그것만 다시 실행한다 (시뮬레이션은 결과가 없는 덱만 제출. 전부 다시 내려면 6번).
- corner 작업은 각 단계 안에 있다: Vtsat·corner MC 덱(1), 그 시뮬레이션(2), corner 위치와 MC 결과(3), corner 보정(4).
- 학습은 검증용(조건 15 % 제외)과 최종(전체 데이터, `02_train/<mode>_all`)을 모두 만든다. corner 보정은 최종 모델에 맞춘다.
- `✓` 끝남, `○` 할 일, `△` 다시 필요 (앞 단계의 결과가 더 새것), `✗` 실패.
- 병렬 수, 스레드 수 등은 각 단계의 "옵션" 에서 바꾼다. 바꾼 값은 `~/.vminkit_start.json` 에 남고 한번에 진행에도 쓴다.
- 다음에 실행하면 마지막에 쓰던 대상으로 바로 열린다.

`--limit` 으로 덱을 일부만 만들었으면 `○ 덱 생성 (read 1000/2000개만 있음)` 으로 보이고, 한번에 진행할 때 나머지를 만들지 묻는다.
실행 전에 실제 명령(python vminkit/...)을 보여 주므로 아래 CLI 를 외울 필요가 없다. 실패 기록과 시뮬레이션 집계는
`work_dir/.vminkit_steps.json` 에 있다.

## 노드 설정 (INI)

거의 안 바뀌는 cell 설정과 자주 바뀌는 PDK 정보를 나눈다. `start.py` 의 "새 node / cell 만들기" 가 질문으로 만들어 준다.

```
nodes/                      공용 폴더(vminkit/nodes)와 내 작업 폴더(nodes) 두 곳에서 찾는다. 같은 이름이면 내 것이 우선
  common.ini                template 경로(INCLUDE / SNMR / BWRM / TR), 측정 이름, 덱·결과 폴더, 수율 목표 등 공용 기본값
  8nm/cells/HD.ini          트랜지스터 모델 이름, 크기, fin 수, 온도, Vop, 공정 변동 범위
  8nm/pdk/LPP_v1.1.ini      SPICE_LIB, corner. 파일 이름 = <PLATFORM>_<VERSION>
work/8nm/HD/LPP_v1.1/       결과. config.json = 합쳐진 최종 적용값
```

- 예시 파일은 `configs/nodes_example/` 에 있다. 직접 편집하려면 `cp -r vminkit/configs/nodes_example 작업폴더/nodes` 뒤 TODO 를 채운다.
- **PDK 업데이트**: 메뉴 "PDK 업데이트" 에서 기존 PDK 를 복사해 VERSION 과 SPICE_LIB 만 바꾸고, 돌릴 cell 을 고른다 (여러 개 가능).
- 특정 cell 만 다르면 PDK 파일에 덮어쓸 값만 적는다.

  ```ini
  [ULL]                     # ULL cell 의 SPICE_LIB, CORNER ...
  SPICE_LIB = /pdk/ull.lib
  [ULL.PU]                  # ULL cell 의 PU 만
  MODEL = pch_ull
  [ULL.CONDITION]           # 다른 묶음도 [cell.묶음] 으로
  READ_TEMP = 105
  ```
- 우선순위: 기본값 < common.ini(공용 < 내 폴더) < cell < PDK < PDK 의 `[cell]`.
- template 의 다른 `#이름#` 은 `[VALUES] 이름 = 값` (한 용도만이면 `[VALUES.SNMR]`, `[VALUES.BWRM]`, `[VALUES.TR]`).
  INI 항목에 없는 고급 설정은 `[ADVANCED]` 에 아래 JSON 의 경로로: `simulate.queue = "pss_short"`.
- template 은 용도마다 따로 적는다. corner MC 덱은 SNMR / BWRM template 을 같이 쓴다. 다른 PDK 나 cell 만 다르면 그 INI 의 `[TEMPLATE]` 에 다른 것만 적는다.
- 덱을 다른 디스크에 두려면 `[DECK] DECK_DIR = /scratch/...`. template 상대경로는 그 INI 파일 폴더 기준이다.
- 덱을 만들기 전에 빠진 값, 없는 파일, 잘못된 숫자를 한꺼번에 알려 준다.
- 덱이나 결과가 이미 있는데 INI 값이 바뀌면 다른 항목을 보여 주고 멈춘다. 되돌리거나, 새 PDK 버전으로 따로 돌리거나,
  start.py 에서 "바뀐 값으로 계속" 을 고른다 (예전 값은 `config_<시각>.json` 으로 남는다).
- 모든 단계의 `--config` 에 `8nm/HD/LPP_v1.1` 을 그대로 쓸 수 있다. 예전 JSON 도 계속 되고, 메뉴 "JSON 설정을 INI 로 바꾸기" 로 옮길 수 있다.
  변환하면 최종 적용값을 JSON 과 하나씩 대조해서 다른 것을 보여 준다. 이미 만든 덱·결과 폴더는 PDK 파일의 `[<cell>.DECK]` 로 이어진다
  (실행 폴더 기준 상대경로. 실행 폴더 밖이면 절대경로).
  같은 PDK 에 cell 을 더 변환하면 그 PDK 파일에 cell 별로 다른 값만 `[<cell>]` 로 더한다. 고치기 전 파일은 `.bak_<시각>` 으로 남는다.

<details><summary>INI 항목 ↔ JSON 키 대응표</summary>

| INI | JSON |
|---|---|
| `[TEMPLATE] INCLUDE` | `deck_template.include` |
| `[TEMPLATE] TR` | `corners.template` |
| `[TEMPLATE] SNMR` | `modes.read.template` |
| `[TEMPLATE] BWRM` | `modes.write.template` |
| `[MEASURE] TR_FILE` | `corners.result.pattern` |
| `[MEASURE] TR_PU` | `corners.result.pu` |
| `[MEASURE] TR_PG` | `corners.result.pg` |
| `[MEASURE] TR_PD` | `corners.result.pd` |
| `[MEASURE] TR_UNIT` | `corners.result.unit` |
| `[MEASURE] SNMR` | `modes.read.result.measure` |
| `[MEASURE] SNMR_FILE` | `modes.read.result.pattern` |
| `[MEASURE] SNMR_LEFT_FILE` | `modes.read.result.left_pattern` |
| `[MEASURE] SNMR_LEFT` | `modes.read.result.left_measure` |
| `[MEASURE] SNMR_RIGHT_FILE` | `modes.read.result.right_pattern` |
| `[MEASURE] SNMR_RIGHT` | `modes.read.result.right_measure` |
| `[MEASURE] SNMR_METRIC` | `modes.read.metric` |
| `[MEASURE] SNMR_UNIT` | `modes.read.value_unit` |
| `[MEASURE] SNMR_FLOOR_MV` | `modes.read.snm_floor_mV` |
| `[MEASURE] BWRM` | `modes.write.result.measure` |
| `[MEASURE] BWRM_FILE` | `modes.write.result.pattern` |
| `[MEASURE] BWRM_LEFT_FILE` | `modes.write.result.left_pattern` |
| `[MEASURE] BWRM_LEFT` | `modes.write.result.left_measure` |
| `[MEASURE] BWRM_RIGHT_FILE` | `modes.write.result.right_pattern` |
| `[MEASURE] BWRM_RIGHT` | `modes.write.result.right_measure` |
| `[MEASURE] BWRM_METRIC` | `modes.write.metric` |
| `[MEASURE] BWRM_UNIT` | `modes.write.value_unit` |
| `[MEASURE] BWRM_FLOOR_MV` | `modes.write.snm_floor_mV` |
| `[TARGET] ARRAY_MB` | `yield_target.array_mb` |
| `[TARGET] YIELD` | `yield_target.yield` |
| `[TARGET] BITS_PER_MB` | `yield_target.bits_per_mb` |
| `[TARGET] Z` | `yield_target.z` |
| `[DECK] N_COND` | `doe.n_cond` |
| `[DECK] PATTERN` | `deck.pattern` |
| `[DECK] VTH_UNIT` | `deck.vth_unit` |
| `[DECK] TR_DIR` | `corners.deck_out_dir` |
| `[DECK] TR_RESULT_DIR` | `corners.sim_dirs` |
| `[DECK] SNMR_NAME` | `modes.read.deck_name` |
| `[DECK] SNMR_DIR` | `modes.read.deck_out_dir` |
| `[DECK] SNMR_RESULT_DIR` | `modes.read.sim_dirs` |
| `[DECK] SNMR_MC_DIR` | `corner_mc.deck_out_dir.read` |
| `[DECK] SNMR_MC_RESULT_DIR` | `corner_mc.sim_dirs.read` |
| `[DECK] BWRM_NAME` | `modes.write.deck_name` |
| `[DECK] BWRM_DIR` | `modes.write.deck_out_dir` |
| `[DECK] BWRM_RESULT_DIR` | `modes.write.sim_dirs` |
| `[DECK] BWRM_MC_DIR` | `corner_mc.deck_out_dir.write` |
| `[DECK] BWRM_MC_RESULT_DIR` | `corner_mc.sim_dirs.write` |
| `[CONDITION] VOP` | `doe.vops` |
| `[CONDITION] READ_TEMP` | `modes.read.temperature_C` |
| `[CONDITION] WRITE_TEMP` | `modes.write.temperature_C` |
| `[CORNER] NAMES` | `corners.names` |
| `[CORNER] VTSAT_VDD` | `corners.vdd` |
| `[CORNER] VTSAT_TEMP` | `corners.temperature_C` |
| `[CORNER] USE_INCLUDE` | `corners.use_include` |
| `[CORNER] PER_TEMPERATURE` | `corners.per_temperature` |
| `[CORNER] MC_POINTS` | `corner_mc.n_points` |
| `[CORNER] MC_SEED` | `corner_mc.seed` |
| `[CORNER] MC_WIDTH` | `corner_mc.width` |
| `[CORNER] SNMR_MC_CORNERS` | `corner_mc.corners.read` |
| `[CORNER] BWRM_MC_CORNERS` | `corner_mc.corners.write` |
| `[DOE] METHOD` | `doe.method` |
| `[DOE] DECK_PREFIX` | `doe.deck_prefix` |
| `[DOE] START` | `doe.start` |
| `[DOE] N_DESIGN` | `doe.n_design` |
| `[DOE] WL_RATIO_ONE` | `doe.wl_ratio.one_fraction` |
| `[DOE] WL_RATIO_DECIMALS` | `doe.wl_ratio.decimals` |
| `[DOE] CPL_ZERO` | `doe.cpl.zero_fraction` |
| `[DOE] CPL_DECIMALS` | `doe.cpl.decimals` |
| `[DOE] CPL_MODES` | `doe.cpl.modes` |
| `[DOE] SNMR_SEED` | `doe.seeds.read` |
| `[DOE] SNMR_QUADRANT` | `doe.quadrant_weights.read` |
| `[DOE] BWRM_SEED` | `doe.seeds.write` |
| `[DOE] BWRM_QUADRANT` | `doe.quadrant_weights.write` |
| `[VARIATION] WL_RATIO` | `doe.wl_ratio.range` |
| `[VARIATION] CPL` | `doe.cpl.range` |
| `[VARIATION] NFET_VT` | `doe.ranges.cn` |
| `[VARIATION] PFET_VT` | `doe.ranges.pu` |
| `[VARIATION] PGPD_VT_SKEW` | `doe.ranges.sk` |
| `[VARIATION] LOCAL` | `doe.ranges.loc` |
| `[VARIATION] MOBILITY` | `doe.ranges.mom` |
| `[VARIATION] PGPD_LOCAL_SKEW` | `doe.ranges.l_sk` |
| `[VARIATION] PGPD_MOBILITY_SKEW` | `doe.ranges.m_sk` |
| `[SIMULATE] VERSION` | `simulate.version` |
| `[SIMULATE] COMMAND` | `simulate.command` |
| `[SIMULATE] QUEUE` | `simulate.queue` |
| `[SIMULATE] USER` | `simulate.user` |
| `[SIMULATE] JOBS` | `simulate.jobs` |
| `[SIMULATE] STATUS_COMMAND` | `simulate.status_command` |
| `[SIMULATE] JOBID_REGEX` | `simulate.jobid_regex` |
| `[SIMULATE] POLL_SEC` | `simulate.poll_sec` |
| `[SIMULATE] CLEANUP` | `simulate.cleanup.enabled` |
| `[SIMULATE] CLEANUP_KEEP` | `simulate.cleanup.keep` |

표에 없는 값: 트랜지스터 모델 이름·크기·fin 수·OFFSET 은 `deck_template.values` / `corners.values` 의 `#이름#` 이고, 그 밖의 JSON 키는 변환할 때 `[ADVANCED]` 에 그대로 옮긴다.

</details>


## 공용(추천) 모델

`vminkit/models/<node>/<cell>/<PDK>/` 에 있는 모델은 모두의 GUI 에 "추천 모델" 로 나온다. 메뉴 "공용 폴더에 올리기" 로
복사하거나, `work/` 의 같은 폴더(config.json, 02_train, 00c_corners, 00d_corner_mc)를 손으로 옮겨도 된다. 덱은 필요 없다.
버전마다 폴더가 따로라 예전 버전도 남고, 같은 platform 에서 가장 높은 버전에 "최신" 이 붙는다.
`nodes/`, `models/` 는 git 이 무시한다. 코드 폴더가 아닌 곳에 두려면 환경변수 `VMINKIT_SHARED=/경로`.

## PrimeSim 배치 실행: 00s_simulate

```bash
python vminkit/00s_simulate.py --config ... --target decks --dry-run       # 명령만 확인
python vminkit/00s_simulate.py --config ... --target decks                 # 학습 덱 (corners / corner_mc 도 가능)
python vminkit/00s_simulate.py --config ... --dir /path/to/decks           # 폴더 직접
python vminkit/00s_simulate.py --config ... --target decks --status        # 상태만 보기
python vminkit/00s_simulate.py --config ... --target decks --no-wait       # 제출만 하고 끝내기
python vminkit/00s_simulate.py --config ... --target decks --clean --dry-run   # 이미 끝난 폴더에서 지울 파일 보기
```

덱마다 덱 폴더에서 `primesim_sub -spice -v {version} -short -i {덱.in} -o {덱 이름}` 을 실행한다.
version 은 `deck_template.values.SPICE_LIB` 의 .lib 에서 `PrimeSim HSPICE:` 줄의 ':' 뒤 (못 찾으면 2024.09-SP1-3).
로그 `work_dir/00s_simulate/run_<시각>.log`.

**다시 실행하면** 완전한 결과가 있는 덱은 건너뛰고, LSF 에서 도는 덱은 그대로 두고, 나머지만 제출한다.

| 상태 | 뜻 | 다시 실행하면 |
| --- | --- | --- |
| 결과 있음 | job 이 끝났고 결과 내용이 완전함 (MC: avg/std 행 또는 표본 수가 monte 값 이상) | 건너뜀 (`--redo` 면 제출) |
| RUN, PEND 등 대기/실행 | LSF 에 살아 있음 (결과 파일이 보여도) | 건너뜀 (`--redo` 도 안 냄) |
| 실패 | kill 됐거나 끝났는데 결과가 없음·잘림 | 제출 |
| 덱이 바뀜 | 제출한 뒤 덱 내용이 달라짐 | 제출 |
| 상태 모름 | JOBID 를 모르거나 bjobs 가 답하지 않음 | 안 냄 (`--resubmit` 면 제출) |

`대기/실행` 은 화면에서 RUN, PEND (그 밖에 SSUSP 등)로 나누어 덱 수를 센다. `--status` 는 LSF 큐의 내 job 전체 수도 같이 보여 주므로
`bjobs` 결과와 바로 비교할 수 있고, 조회가 안 되면 실행한 명령과 실제 출력을 보여 준다.

제출 기록은 덱 폴더의 `.vminkit_jobs.jsonl` (예전 `.vminkit_submitted` 도 읽음). 다시 제출할 때 옛 결과는 `.stale` 을 붙여
두었다가 새 결과가 완전하면 지운다.

**부산물 정리**: 결과가 완전하고 job 이 끝난 덱의 `.out` `.log` `.lis` `.pvadir` 등을 지운다. 입력(`.in` 등), `.md0`/`.mt0` 등
측정 결과, csv 는 남긴다. 실패한 덱은 원인을 볼 수 있게 전부 남긴다. 별도 메뉴나 확인 없이, 제출하는 동안과 RUN/PEND 를
집계하는 동안(기본 60초마다, `simulate.poll_sec`) 끝난 덱부터 계속 지운다. 도구를 중간에 끄면 job 은 계속 돌고, 같은 명령을 다시
실행하면 이어서 관리한다. 터미널을 닫아도 계속하려면 tmux 나 nohup 안에서 실행한다. `--no-clean` 이나
설정 `"simulate": {"cleanup": {"enabled": false}}` 로 끈다. 더 남길 파일은 `"cleanup": {"keep": ["*.lis"]}`.

명령을 바꾸려면 설정 `"simulate": {"command": "primesim_sub -spice -v {version} -short -i {deck} -o {out}"}`.

| 단계 | 스크립트 | 상태 |
| --- | --- | --- |
| 0. 덱 생성 | `00_gen_decks.py` | 완료 |
| 1. 데이터 추출 | `01_extract.py` | 완료 |
| 2. 학습 | `02_train.py` | 완료 |
| 3. 평가 | `03_evaluate.py` | 완료 |
| 4. 활용 (GUI) | `04_studio.py` | 완료 |

## 준비

```bash
python3.8 -m venv .venv && . .venv/bin/activate
pip install -r vminkit/requirements-py38.txt
```

노드 설정은 위의 "노드 설정 (INI)" 를 쓴다. JSON 으로 직접 쓰려면 `configs/example_node.json` 을 복사한다.

## 0단계: 시뮬레이션 덱 생성

Vop 당 덱 수는 설정 `doe.n_cond` 하나로 정한다 (기본 2000). 줄여도 조건은 항상 2000개 설계의 앞부분이라
`n_cond: 1000` = 예전 덱 TT-1 ~ TT-1000 과 같은 조건이다 (`--limit 1000`, budget_curve 평가와 같음).
그래서 이미 돌린 결과를 그대로 쓸 수 있고, 01_extract 는 conditions 표 밖의 덱(TT-1001~)을 자동으로 뺀다.
학습·평가·corner 보정·GUI 에는 덱 수가 박혀 있지 않다.

```bash
python vminkit/00_gen_decks.py --config vminkit/configs/my_node.json --preview   # 바뀌는 줄만 확인
python vminkit/00_gen_decks.py --config vminkit/configs/my_node.json --limit 3   # Vop당 3개 스모크
python vminkit/00_gen_decks.py --config vminkit/configs/my_node.json             # 전체
```

- 덱 하나 = `include.param.tpl`(채움) + mode template(`snmr.tpl` / `bwrm.tpl`, 채움).
  template 파일은 툴에 넣지 않고, 설정에 경로만 적는다 (`deck_template.include`, `modes.<mode>.template`).
- template 의 `#이름#` 을 바꾼다. 값의 출처:
  - `deck_template.values`: 노드 공통 고정값 (라이브러리, 코너, 모델명, 사이즈, NFIN, OFFSET_*, MC 횟수 ...)
  - `modes.<mode>.values`: mode 별 값 (`TEMP` 등)
  - 덱마다 코드가 채움: `VTMSKEW_/VTSLSKEW_/MOMSKEW_{PU,PG,PD}`(조건), `VDDA`(= Vop)
  - 값을 `"=VOP"` 로 적으면 그 덱의 Vop 가 들어간다 (예: `VWL`, `VBL`).
- 멈추는 경우: template 에 있는데 값이 없는 이름, 아직 `"TODO"` 인 값, 채운 뒤에도 남은 `#이름`
  (`#OFFSET_TEMP)` 처럼 `#` 짝이 안 맞는 오타 포함).
- 10번째 축 `wl_ratio`: 조건마다 `doe.wl_ratio.range`(기본 0.8~1.0) 안에서 뽑고, 덱의 `VWL = Vop x wl_ratio`
  로 넣는다 (read·write 둘 다). 9D 와 다른 난수열이라 9D 조건은 논문과 그대로다. `range` 를 `null` 로 두면 1.0.
  `one_fraction`(기본 0.2) 만큼의 조건은 정확히 1.0 으로 고정해서 assist 없는 기준 데이터를 반드시 포함한다.
- 11번째 축 `cpl` (cell power lowering, write assist, %): `doe.cpl.modes`(기본 write) 의 덱만 조건마다
  `doe.cpl.range`(기본 0~20 %) 안에서 뽑아 셀 전원만 `VDDA = Vop x (1 − CPL/100)` 로 낮춘다. 다른 mode 는 0.
  `#VDDA#` 는 `.param VOP` 정의에도 쓰여 그대로 두고, `.param VDDA` 줄의 `#OFFSET_VDDA#` 만
  (설정 OFFSET_VDDA − Vop x CPL/100) 으로 바꾼다 (VOP · VWL · VBL 줄의 #OFFSET_VDDA# 는 그대로).
  `.param VDDA` 줄에 `#OFFSET_VDDA#` 가 없으면 멈춘다.
  VWL 은 그대로 Vop x wl_ratio. 9D · wl_ratio 와 다른 난수열이라 기존 조건은 그대로다. `zero_fraction`(기본 0.2)
  만큼은 정확히 0. `range` 를 `null` 로 두면 CPL 없음. 자리표시자 template 방식에서만 된다.
- 덱 이름은 `deck_name` (기본 `{metric}_{prefix}-{no}_{vop}V.in`, 예: `SNMR_TT-17_0.6V.in`).
- (예전 방식) `template` 대신 `template_dir` 을 주면 Vop별 template 의 `.param X = '(A) + B'` 에서 A 를 바꾼다.
- 조건은 논문과 같은 방식이다: 9D, 2000 조건, numpy PCG64, (cn, pu) 사분면 가중
  (read 는 FSG, write 는 SFG 쪽을 촘촘히), read seed 2027 / write seed 2028.
  기본값으로 돌리면 논문 조건과 숫자 하나까지 같다. 범위·개수·Vop 는 설정의 `doe` 에서 바꾼다.
  `"method": "sobol"` 로 Sobol 도 쓸 수 있다.
- template 의 `.param VTMSKEW_PU1 = '( A ) + B'` 에서 A 만 바꾸고, 한 파라미터가 정확히 2번
  (인스턴스 1/2) 나오지 않으면 멈춘다.
- 덱 이름은 template 의 `TT-1` 을 `TT-<번호>` 로 바꾼 것. 번호는 Vop 마다 1부터.
- 출력: `deck_out_dir/*.in`, `deck_out_dir/conditions_<mode>.csv`(덱 ↔ 조건표),
  `work/<노드>/00_gen_decks/gen_<mode>.md`(범위, 사분면 비율, 조건 checksum).

덱을 PrimeSim 으로 돌린 뒤, 결과가 있는 폴더를 `sim_dirs` 에 적고 1단계로 간다.

## 1단계: 데이터 추출

```bash
python vminkit/01_extract.py --config vminkit/configs/my_node.json --workers 8
```

- 덱(`*.in`)의 `.param` 에서 VTMSKEW / VTSLSKEW / MOMSKEW (PG·PD·PU), VOP, `.temp` 를 읽어
  논문 9D 축(cn, sk, pu, lpu, l_com, l_sk, mpu, m_com, m_sk)으로 바꾸고, `VWL / VOP` 를 10번째 축
  `wl_ratio` 로 저장한다 (덱에 VWL 이 없으면 1.0). `cpl` 은 conditions 표 값 (표가 없으면 (1 − VDDA/VOP) x 100,
  CPL 이전 표면 0).
- read: `{stem}.md0`(.dc 해석 결과)의 `snmr_diagonal` MC 표본에서 mu / sigma / median / n.
- write: `{stem}.mt0`(.tran 해석 결과)의 `bwrm_min`(= min(bwrm_1, bwrm_2)) MC 표본에서 같은 통계.
  (a0/a1 두 파일로 나뉜 경우는 `min_left_right` 로 index 를 맞춰 min 을 취한다.)
- 결과 파일 이름·확장자는 `result.pattern` 으로 바꾼다 (`{stem}` = 덱 이름).
- 줄바꿈된 `.mt0` 도 읽는다 (`core/primesim.py`, 기존 `python/src/primesim_io.py` 와 같은 코드).

결과 (`work/<노드>/01_extract/`):

| 파일 | 내용 |
| --- | --- |
| `dataset_<mode>.csv` | 조건 x Vop 당 한 행, 값은 mV. 2단계 입력 |
| `qc_<mode>.md` | Vop별 요약과 문제 목록. 이걸 보고 다음 단계로 갈지 판단 |
| `qc_issues_<mode>.csv` | 문제 행 전체 (결과 누락, Vop 역전, 온도 불일치, 표본 수 부족 등) |
| `qc_<mode>.png` | mu / sigma / z 분포, Vop 곡선 |
| `samples_<mode>.npz` | `--save-samples` 일 때 덱별 원시 MC 표본 |

축 값: sim_dirs 나 deck_out_dir 에 00_gen_decks 가 쓴 `conditions_<mode>.csv` 가 있으면 덱 이름으로 찾아 그 값을 쓴다 (덱 .param 을 다시 읽으면 템플릿 문법에 따라 틀릴 수 있음. 실제로 VTSLSKEW 가 0 으로 읽혀 sigma 학습이 실패한 적 있음). 덱에서 읽은 값과 다르면 QC 에 `deck_axes_differ_from_conditions` 로 남는다.

QC 는 문제를 표시만 하고 자동으로 고치지 않는다. 이미 결과가 있으면 멈추고, `--force` 를 줘야 덮어쓴다.

## 2단계: 학습

```bash
python vminkit/02_train.py --config vminkit/configs/my_node.json                 # read, write 둘 다
python vminkit/02_train.py --config ... --mode read --fit-rows 4000
python vminkit/02_train.py --config ... --exclude bad_decks.csv                  # QC 에서 뺄 덱
python vminkit/02_train.py --config ... --holdout 0 --tag all                    # 평가 끝난 뒤 전체로
```

- 논문(`manuscript/code/v_b_forward.py`)과 같은 모델 구조: 입력 10축 + Vop, mu 는 GP, sigma 는 log sigma
  GP (둘 다 Matern 5/2 + ARD), MC 잡음(sigma/√N, sigma/√(2N))은 고정 잡음 + 추가 잡음은 학습,
  조건 단위 hold-out 15 % (seed 42).
- numpy + scipy 만으로 CPU 에서 돈다 (torch, scikit-learn, GPU 불필요). 하이퍼파라미터는 train 행 중
  `--fit-rows`(기본 3000) 행으로 L-BFGS 로 찾고, 그 값으로 train 전체를 넣은 exact GP 를 최종 모델로 만든다.
  메모리: 하이퍼파라미터 단계 약 7 x fit_rows² x 8 byte (3000행 0.5 GB), 최종 모델 출력 2개 x N² x 8 byte
  (8500행 1.2 GB). 메모리가 모자라 Killed 가 나면 `--fit-rows` 를 줄인다.
- 논문 코드와 다른 점: 논문은 gpytorch float32 잡음 하한(분산 1e-4) 때문에 mu 의 MC 잡음(약 0.2 mV)이
  10 mV 로 올려져 학습됐다. 여기서는 출력 표준화 + float64 로 실제 MC 잡음이 그대로 들어간다.
- sigma 데이터 검사 (논문 `python/src/final_data.py` 의 audit 규칙을 자동화): 같은 조건의 Vop 곡선에서
  sigma 가 추세를 8 % 넘게 벗어난 칸은 학습에서 뺀다 (`sigma_dropped.csv`). 끄려면 `--sigma-qc keep`,
  기준은 `--sigma-tol 0.08`. sigma 가 1 % 틀리면 Vmin 이 수 mV 틀리므로 손상된 칸 몇 개가 Vmin RMSE 를 크게 키운다.
- `--sigma robust`: 표준편차 대신 분위수 sigma ((P84 - P16) / 2) 로 학습한다. MC 표본 중 튀는 값이 있으면
  표준편차가 부풀기 때문. 01_extract 를 다시 돌려야 `sigma_robust_mV` 열이 생긴다
  (`qc_<mode>.md` 의 "표준편차/분위수 sigma" 가 1.00 에서 멀면 이 옵션을 쓴다).
- `--exclude`: `deck` 열이 있는 csv(예: `qc_issues_read.csv` 를 골라 저장한 것) 또는 한 줄에 덱 하나인 txt.
- 출력 (`work/<노드>/02_train/<mode>/`): `model.pkl`, `meta.json`, `split.csv`, `train.md`.

## 3단계: 평가

```bash
python vminkit/03_evaluate.py --config vminkit/configs/my_node.json --mode read
```

- `eval.md` 의 "Vmin 오차가 어디서 오는가": mu 만 / sigma 만 예측값으로 바꿨을 때의 Vmin RMSE, Vop별 sigma
  상대오차, Vmin 오차가 가장 큰 조건 10개의 Vop별 sigma·mu (데이터 문제인지 모델 문제인지 구분용).
- hold-out 조건으로 mu / sigma RMSE·R², Vmin RMSE (|오차| P50 / P90 / 최대, Vmin ≤ 0.7 V 구간,
  wl_ratio = 1 / < 1 따로)를 계산한다. 논문 v_b_forward.py 와 같은 Vmin 규칙 (censored 조건 제외).
- 출력 (`work/<노드>/03_evaluate/<mode>/`): `eval.md`, `eval.json`, `parity.png`, `holdout_vmin.csv`,
  `holdout_predictions.csv`.
- 괜찮으면 `02_train.py --holdout 0 --tag all` 로 전체 데이터 모델을 만들어 4단계에서 쓴다.

## 4단계: 활용 (GUI, Vmin Studio)

```bash
python vminkit/04_studio.py --config vminkit/configs/my_node.json        # 그 노드의 02_train 모델을 찾아 연다
python vminkit/04_studio.py --model work/my_node/02_train/read_all/model.pkl work/my_node/02_train/write_all/model.pkl
python vminkit/04_studio.py                                             # 추천 모델 / 내 모델 목록에서 고르기
python vminkit/04_studio.py --config 8nm/HD/LPP_v1.1                    # 현재 폴더 work/ 의 그 모델 바로 열기
```

- 첫 화면과 [모델 고르기] 에서 node → cell → PDK 로 고른다. "내 모델" 은 현재 폴더의 work/ 에서 찾고, 다른 작업 폴더는
  "폴더 선택" 으로 바꾼다 (최근 폴더는 기억). 다른 모델을 고르면 열려 있던 모델은 닫힌다. 위쪽에 지금 모델의 이름과 폴더가 보인다.

- PySide6 + matplotlib. Python 3.8 에서는 `pip install "PySide6<6.7"` (6.6.x 가 3.8 을 지원하는 마지막 버전,
  리눅스는 glibc 2.28 이상 = RHEL/CentOS 8 이상). 리눅스 서버에서는 X11 화면(MobaXterm, `ssh -X`, VNC)에서 실행한다.
  `libEGL.so.1` / `libxkbcommon` 등이 없다는 오류는 OS 의 Qt 의존 라이브러리가 빠진 것이다.
- 축 이름·개수, 학습 범위, Vop, 기본 z 목표는 모델 `meta`(02_train 이 저장)에서 자동으로 온다. 노드나 축이 달라도
  코드를 고칠 필요가 없다. 설정으로 열면 mode 마다 `_all`(전체 데이터 모델)을 기본으로 고른다.
- 왼쪽: 수율 목표(array Mb + yield → z, 또는 z 직접 입력)와 공정 변수 표 (행 = Vt shift / Local / Mobility, 열 = PU / PG / PD).
  칸을 누르면 바로 입력할 수 있고, 표 아래에 그 칸의 슬라이더와 −/+ 가 나온다. ↑/↓ 와 −/+ 는 1 mV (또는 0.01, 1 %) step.
  막대는 기준값 눈금에서 현재 값까지 칠한다. 바뀐 칸 = 파랑, 되돌리기 = 화살표 또는 슬라이더 더블클릭.
  수율 목표와 Global corner 는 제목 줄을 누르면 펼쳐진다. 조건 저장 / 열기 / 복사는 [계산] 위. 슬라이더 끝 = 학습 데이터 범위,
  범위 밖 값도 입력할 수 있다 (화면에 외삽 표시는 없음, CSV `비고` 열에만 남는다). 축은 화면에서 이름으로 보인다 (cn = NFET Vt shift,
  pu = PFET Vt shift, sk = PD,PG skew, lpu / l_com / l_sk = PFET / NFET Local variation, PD,PG Local skew,
  mpu / m_com / m_sk = PFET / NFET Mobility, PD,PG Mobility skew). 일괄 예측 CSV 열 이름은 원래 키 그대로.
- NFET 입력은 PG / PD 따로만 (공통 + skew 입력 없음). PG, PD 를 넣으면 모델에는
  cn = (PG+PD)/2, sk = (PG−PD)/2 로 바꿔 넣는다 (local, mobility 도 같은 식, 덱 정의 PG = 공통 + skew, PD = 공통 − skew).
  sweep / Contour 축은 모델 축(cn, sk) 그대로.
- 값을 바꿔도 바로 계산하지 않는다. 왼쪽 아래 [계산] (Ctrl+Enter) 을 눌러야 모든 탭에 반영된다
  (바뀐 뒤 아직 계산 안 했으면 버튼이 주황색, 이전 Vmin 값은 흐리게).
- Assist
  - WLUD (read assist) = 모델 입력축 `wl_ratio` (VWL / VDD). read·write 둘 다에 학습된 대로 반영된다.
  - NBL (write assist, %) = 학습 데이터에 없는 가상 축. write 의 z = (μ + Vop × NBL%) / σ, read 에는 영향 없음.
    단순 계산이라 학습 범위가 없다 (슬라이더 폭 0~20 % 는 조작용).
  - CPL (write assist, %) = 모델 입력축 `cpl` (VDDA = Vop x (1 − CPL)). write 모델에만 학습된 대로 반영.
    read 모델은 학습 데이터가 cpl = 0 하나뿐이라 (학습값 하나로 고정된 축) 항상 0 으로 넣고 영향 없음으로 본다.
    두 축 모두 sweep / Contour 축으로 고를 수 있다.
  - NBL 과 CPL 은 하나만 쓴다. 한쪽이 0 이 아니면 다른 쪽은 왼쪽 패널, 축 선택, 민감도에서 빠지고 0 으로 되돌리면 다시 쓸 수 있다.
    일괄 예측 CSV 의 한 행에 둘 다 있으면 그 행은 계산하지 않고 `status` 에 오류로 적는다.
- Global corner: `work_dir/00c_corners/corners.json` (00c 단계가 25°C 에서 뽑은 TT 대비 FFG/SSG/FSG/SFG 의
  Vtsat 차이, cn·sk·pu 축, read·write 공통) 을 모델을 열 때 자동으로 찾는다 (없으면 [열기…]).
  Global 개선 % 만큼 corner 가 TT 쪽으로 줄어든다 (offset × (1 − 개선%)).
- 기준 [TT | Worst corner]: 현재 조건 Vmin, 단일축 탭 안에서 고른다 (두 탭이 같이 바뀜). Contour 는 X / Y 중 하나라도 Vtsat 축(cn, sk, pu)이 아닐 때만 고를 수 있다.
  Worst corner = 왼쪽 조건을 TT 로 보고 read 는 FSG, write 는 SFG corner 점의 Vmin. corner 오프셋(cn, sk, pu)은
  기본은 `00c_corners/corners.json` (25 °C) 하나를 모든 mode 에 쓴다 (예전 T125/, Tm40/ 가 있어도 무시).
  노드 설정 `corners.per_temperature: true` 로 열면 (`--config` 또는 [설정 JSON 에서 찾기]) 모델 온도와 같은
  corners.json 을 고르고, 없으면 가장 가까운 온도. 설정 없이 모델만 열면 false 로 본다.
- 시점 [T0 | EOL]: 현재 조건 Vmin, 단일축, Contour 탭에서 고른다 (세 탭이 같이 바뀜). 학습된 모델은 그대로 두고 조건만 옮긴다.
  - 왼쪽 "EOL 열화": PU / PG / PD 별 Vt shift (mV, + = slow) 와 Local 증가 (%, T0 값 × (1 + %)), Guard band (mV).
    기본값은 모두 0 이고 값은 사용자가 넣는다. 조건 저장 / 열기에 함께 저장된다.
  - 각 탭의 목표 Vmin = T0 목표 (Guard band 포함). EOL 목표 = T0 목표 + Guard band.
  - 현재 조건 Vmin: T0 / EOL Vmin, 차이, 목표별 마진과 PASS / FAIL. Vop 곡선은 실선 EOL, 점선 T0. corner 표는 EOL 값.
  - 단일축: 실선 EOL, 점선 T0. 초록 구간 = T0 과 EOL 목표를 모두 만족. Contour: 색 = EOL Vmin, 검은 선 = EOL 목표, 보라 선 = T0 목표.
    두 탭의 축 값은 T0 값이다 (그 공정으로 만든 셀이 열화한 뒤의 Vmin).
  - 열화를 더한 조건이 학습 범위를 넘으면 CSV `비고` 에 `축 외삽` 으로 남는다. Assist 평가, 민감도, 일괄 예측은 T0 기준.
- signoff corner 보정: `work_dir/00d_corner_mc/<mode>/correction.pkl` (00d_corner_mc.py) 이 있으면 모델을 열 때 읽어
  GP 예측 μ, σ 에 corner MC 잔차를 더한다 (TT 에서 0, corner 에서 1 인 매끈한 가중치, 불확도는 그대로).
  model.pkl 은 그대로라 보정 전/후를 언제든 바꿔 본다: 왼쪽 Global corner 아래 [MC corner 보정] = worst (기본,
  점마다 보정 전/후 중 나쁜 쪽) / 보정 후 / 보정 전 (끔). 보정 파일이 없으면 이 선택은 비활성이고 이유(찾은 경로,
  읽기 실패, 다른 모델로 만든 보정)가 바로 아래에 나온다. Contour 는 보정을 쓰는 동안 보정 전 목표선을 점선으로
  겹치고, CSV 에 `<모드> Vmin 보정 전 (V)` 열을 더한다.
- 계산은 버튼을 눌렀을 때만: 왼쪽 [계산] = 현재 조건 Vmin 탭, sweep / Contour / 민감도 탭은 각자의 [계산].
  탭을 바꾸거나 기준을 바꿔도 자동으로 계산하지 않는다 (결과가 낡으면 안내 표시).
- 속도: 여러 조건 Vmin 은 GP 를 Vop 9 점에서만 계산하고 Vop 방향 cubic spline 으로 5 mV 격자에 펴서 찾고
  (차이 < 0.5 mV), GP 평균은 행렬곱 + 여러 스레드로 계산한다. 8500행 모델에서 Contour 25×25 가 모델당 약 0.7 s.
- 탭
  - 현재 조건 Vmin: 조건 한 점의 모드별 Vmin, 칩 Vmin(= 모드 중 가장 높은 값),
    corner 별 Vmin 표, μ / σ / z 의 Vop 곡선 (Worst 기준이면 그 모드의 worst corner 점에서).
    위 한 줄에 Vmin 값(왼쪽)과 corner 표(오른쪽), 나머지 높이는 모두 Vop 곡선. 창 폭이 1360 px 보다 좁으면 위아래로 놓인다.
  - 단일축: 한 축만 움직일 때 Vmin, 목표 Vmin 을 만족하는 구간 (1축 inverse).
  - Assist 평가: 세로 WLUD (위 = 1.00), 가로 NBL 또는 CPL 선택 (왼쪽 = 0 %), 1 % 격자에서 목표 Vmin pass(파랑) / fail(진회색)
    heatmap. 기준 [TT | Worst corner], 보기 Vmin(모드 max) 또는 모드 하나, WLUD 하한·NBL 상한 입력,
    셀 Vmin(mV) 표시, CSV (격자별 Vmin + pass). 목표만 바꾸면 다시 계산 없이 다시 그린다.
  - Contour: 두 축 평면의 Vmin contour 와 목표 Vmin 경계, 모드별 한계선, 만족 면적, ★(TT) 주위 corner box.
    두 축이 모두 Vtsat(cn, sk, pu)이면 map 은 기준(TT / Worst)과 상관없이 각 점 자체의 Vmin 이다. corner box 숫자(그 corner Vtsat 으로 구한
    cn, pu 점에서 예측한 Vmin, corner 표와 같은 값)가 그 점의 색과 같다 (자동 테스트로 5 mV 안 확인).
    이때는 기준 선택 대신 [Corner box] 로 box 를 켜고 끈다.
    한 축이라도 Vtsat 이 아니면 기준 [TT | Worst corner] 를 골라 각 점의 TT Vmin 또는 worst corner Vmin 으로 그린다 (box 없음).
    한 축만 Vtsat 이면 그 축 값은 TT Vtsat 이고, Worst 는 거기서 corner 만큼 더 옮긴 점의 Vmin (단일축 Worst 와 같은 값).
    표시 [Vmin | Pass/Fail]: Pass/Fail 은 수율 목표 z 에서 Vmin ≤ 목표 Vmin 인 곳을 흰색, 아닌 곳을 빨간색으로 그린다
    (다시 계산하지 않음, 추정 못 한 점은 fail). CSV 에도 pass 열이 있다.
    색은 Vop 범위(예: 0.4~0.8 V) 고정, 넘는 곳은 조금 더 진한 색. 학습 범위 밖도 외삽값으로 채운다 (경계 표시 없음).
    학습 범위 밖 칸만 그림에서 살짝 smoothing (평면 추세 유지, 범위 안 격자값·corner 숫자·CSV 값은 그대로).
    그릴 때만 범위 밖 값을 경계 ±50 mV 로 누르고, 추정 못 한 점은 이웃 값으로 메운 뒤 4배 격자로 bicubic 보간한다
    (계산값·면적·box 숫자는 그대로). 결과 줄에 목표선 근처 실제 기울기 |∇Vmin| (mV/mV) 를 보여 준다.
    그림은 정사각형, legend 는 color bar 오른쪽.
    X / Y 범위를 직접 넣을 수 있다 (NFET / PFET Vt shift 축 기본 ±100 mV).
    corners.json 에 TT Vtsat(vtsat_mV) 이 있으면 cn / pu 축을 절대값으로 그린다
    (NFET = (PG+PD)/2 + cn, PFET = |PU| + pu, [Vt 절대값] 로 끔).
  - 민감도: 목표 Vmin 까지 항목마다 단독으로 필요한 변화량 (PU / PG / PD 별 Vt·Local·Mobility, WLUD, NBL, CPL).
    현재 Vmin 이 목표보다 높으면 필요 값·필요 변화량, 이미 통과면 허용 하한·상한. 학습 범위 안에서만 찾고,
    혼자서 목표에 못 닿으면 "단독 불가" 와 단독 최저 Vmin. 민감도 열 = 현재값에서 step 만큼 움직였을 때 ΔVmin. TT / Worst corner.
  - 일괄 예측: 축 이름을 열로 가진 CSV → 모드별 Vmin, 칩 Vmin, 결정 모드, 외삽 축 CSV.
- Vmin 규칙은 03_evaluate 와 같다 (`core.vmin.vmin_from_z`). Vop 만 5 mV 격자(`--vop-step`)로 촘촘히 본다.
  가장 낮은 Vop 에서 이미 목표 z 를 넘으면 `≤ 0.40 V`, 가장 높은 Vop 에서도 못 넘으면 `> 0.80 V` 로 표시한다.
- 그림(PNG/PDF/SVG), 조건(json) 저장/불러오기, 탭마다 [CSV 내보내기]:
  현재 조건 Vmin (조건 / 모드별 Vmin ±1σ / Global corner 표), 단일축 (축 값별 Vmin), Contour (조건 / Global corner
  위치·Vmin / 설정 격자 모든 점 Vmin), 민감도, Vop 곡선. 표 여러 개를 제목 줄로 나눠 CSV 하나에 쓴다 (utf-8-sig, Excel 한글 OK).
  Vmin 열은 계산값 그대로 (하한 통과 = Vop 하한), 비어 있던 칸(Vop 상한까지 미달)만 Contour 와 같은 외삽 추정값으로 채우고
  `비고` 열에 `Vop>0.8 외삽` / `≤0.4` / `fail` / `축 외삽` 으로 표시한다. 계산부는 `core/studio_engine.py`.
- 모델을 처음 열 때 GP 행렬을 계산한다 (8500행이면 모델당 약 10~30 s, 메모리 약 1.8 GB). 결과를 `model.pkl` 옆
  `studio_cache/`(쓸 수 없으면 `~/.cache/vminkit_studio/`)에 저장해서 다음부터는 모델당 1 s 안팎으로 열린다
  (디스크: 8500행 모델 하나에 약 1.2 GB). `model.pkl` 을 다시 학습하면 캐시도 자동으로 다시 만든다
  (크기·수정 시각·내용 해시 비교). GUI 를 켜 둔 채 `model.pkl`, `correction.pkl`, `corners.json` 이 바뀌어도
  3초 안팎에 알아채고 그 모델 / corner 를 자동으로 다시 불러온다 (그 뒤 [계산] 을 다시 누름).
  `--no-cache` 로 끌 수 있다.
- GPU: torch 와 CUDA GPU 가 있으면 GP 예측(Contour / sweep / 현재 조건)과 처음 여는 모델의 GP 행렬 계산을 GPU 에서
  float64 로 한다 (결과는 CPU 와 같음, 차이 < 1e-6 mV). 없으면 numpy CPU. `--device cpu|cuda` 로 고를 수 있고,
  쓰는 장치는 모델 정보 창과 모델 불러오기 상태줄에 나온다.
- 속도 확인: `python vminkit/04_studio.py --bench --config node.json` (화면 없이 열기 / 현재 조건 / Contour 25×25 /
  sweep / 민감도 시간을 출력). 8500행 모델, 4코어 CPU 에서 Contour 25×25 가 모델당 약 1 s.

## 시험

```bash
python vminkit/tests/test_gen_decks.py  # 논문 조건과 일치, 덱 생성 → 추출까지 이어지는지
python vminkit/tests/test_extract.py    # 가짜 PrimeSim 덱 60개로 끝까지 실행
python vminkit/tests/test_train.py      # 해석식 가짜 데이터로 학습 → 저장 → 불러오기
python vminkit/tests/test_studio.py     # 가짜 read/write 모델로 Vmin·NBL·corner·sweep·Contour·민감도·일괄 예측 (PySide6 + 화면 있으면 GUI 도)
```

## 덱 수 줄이기 평가 (선택)

```bash
python vminkit/tools/budget_curve.py --config vminkit/configs/my_node.json --mode read
```

이미 돌린 덱으로, Vop 당 덱 수를 250 / 500 / 750 / 1000 / 1250 / 1500 / 2000 개로 줄여 가며 같은 hold-out 에서
mu / sigma / Vmin 오차를 잰다. 덱 수 N 은 `00_gen_decks --limit N` 으로 만들었을 앞쪽 N 개 덱이라
(`conditions_<mode>.csv` 의 deck_no), 권장 N 을 다음 노드에 그대로 쓸 수 있다.
권장 기준은 Vmin |오차| P90 이 전체를 쓴 경우보다 max(10 %, 0.5 mV) 이상 나빠지지 않는 가장 작은 N.
출력: `work/<노드>/02b_budget/<mode>/budget.md`, `budget.csv`, `budget.png`. 크기당 학습 1~3 분.
논문 read 데이터 (2026-12-01): P90 은 250개 4.29, 500개 4.50, 1000개 2.78, 1500개 2.16, 2000개 2.80 mV.

## Global corner (선택): 00c_corners

```bash
python vminkit/00c_corners.py --config vminkit/configs/my_node.json gen       # Vtsat 덱 (fixed corner 5개, 25 °C)
python vminkit/00c_corners.py --config vminkit/configs/my_node.json extract   # → work/<노드>/00c_corners/corners.json
```

Sobol(MC) 덱은 local 변동만 MC 로 돌리고, global 변동은 cn·pu 축이 맡는다 (논문 §V-D 와 같음).
FFG / SSG / FSG / SFG 의 위치는 corner 모델 Vtsat 와 TT Vtsat 의 차이로 정한다:
tr.in.tpl 의 vtsat1_pg · vtsat1_pd · vtsat1_pu 로 cn = (dPG + dPD)/2, sk = (dPG - dPD)/2, pu = d|PU| (TT 대비 mV, 양수 = 느림; 덱 정의 PG = cn + sk, PD = cn - sk 의 역).
Fixed corner 모델로 25 °C 에서 한 번 뽑고 read·write 에 같이 쓴다 (cn·pu 축과 Global 개선 % 모두 25 °C Vt 기준). 설정은 `corners` 항목, Vtsat 템플릿은 경로만 적는다.
GUI 는 corners.json 의 4점에 (1 - Global 개선 %) 를 곱해 Contour 에 box 로 그리고, 가장 나쁜 corner 의 Vmin 으로 판별한다.
기본은 25 °C 하나만 뽑는다 (cn·pu 축, Contour, Global 개선 % 가 모두 25 °C 기준. signoff corner 의 실제 온도 효과는 00d_corner_mc 보정이 corner MC 실측으로 맞춘다). 온도별 corner 위치가 꼭 필요하면 설정 `corners.per_temperature: true` 로 두고 `--temp 125` / `--temp -40` 으로 gen·extract 한다 (출력 `00c_corners/T125/corners.json`).
corners.json 이 있으면 `tools/budget_curve.py` 도 corner box 안의 hold-out 조건만 따로 오차를 잰다.

## Signoff corner 보정 (선택): 00d_corner_mc

```bash
python vminkit/00d_corner_mc.py --config vminkit/configs/my_node.json gen        # FSG/SFG MC 덱 (mode 당 100개)
(덱을 PrimeSim 으로 시뮬레이션)
python vminkit/00d_corner_mc.py --config vminkit/configs/my_node.json extract    # → 00d_corner_mc/<mode>/dataset_<mode>.csv
python vminkit/00d_corner_mc.py --config vminkit/configs/my_node.json fit        # 02_train 뒤. → correction.pkl, fit_<mode>.md
```

학습 덱은 TT + VTMSKEW 로 global 을 흉내 내므로 실제 corner 모델과 어긋날 수 있다 (논문 FSG Vmin +23 mV).
signoff corner(FSG, SFG)를 실제 corner 모델(#CORNER#)로 local MC 해서, 메인 GP 는 그대로 두고 corner 에서의
잔차(mu, log sigma)만 더한다. 논문 docs/decisions/corner_recalibration_20260709.md 의 채택안(per-corner residual)과 같다.
- 덱: corner 2 × Vop 5 × local 조건 `corner_mc.n_points` (기본 10: 1번 nominal + Sobol 9, lpu·l_com·l_sk·mpu·m_com·m_sk·WLUD). VTMSKEW = 0.
  n_points 를 바꿔도 앞 k 개는 같은 조건이라 이미 돌린 결과를 쓴다. `fit_<mode>.md` 의 "local 조건 수를 줄인다면" 표가 k 별 오차를 보여 준다.
  기본 폴더 `work_dir/00d_corner_mc/<mode>/decks` (학습 sim_dirs 와 같으면 멈춘다). 설정 `corner_mc` 는 선택.
- 보정: 논문 방식(Vop 별 잔차) 하나. 잔차가 local 조건에 따라 달라지면 그 차이까지 자동으로 반영한다 (고를 옵션 없음).
  corner 위치는 `00c_corners/corners.json` (25 °C. `corners.per_temperature: true` 면 mode 온도 파일).
- 메인 모델(model.pkl)은 다시 학습하지도 덮어쓰지도 않는다. 결과는 별도 파일 `00d_corner_mc/<mode>/correction.pkl`.
  대상 모델은 Studio 가 여는 `02_train/<mode>_all/model.pkl` (없으면 `<mode>/model.pkl`, `--model` 로 지정).
  다른 모델로 만든 보정이면 Studio 가 경고한다 (잔차는 그 모델 예측과의 차이라 같은 모델로 fit 해야 정확).
- 적용: corner 방향 투영 t (TT 0, corner 1) 의 매끈한 ramp 로 가중 (t ≤ 0 은 0, TT 에서 기울기 0, corner 너머는 직선).
  (cn, pu) 평면 어디서도 꺾이지 않아 사선 Vmin 등고선이 곧게 유지된다. 예전 가중(corner 방향 좁은 능선 +
  t = 0, 1 에서 잘림)은 등고선이 corner 방향을 지나며 V 자로 꺾였다. Global 개선 % 로 box 가 줄면 보정도 그 위치의
  ramp 만큼 준다. `fit_<mode>.md` 에 보정 전/후 corner Vmin 오차가 나온다.
