# 개발 로그 (오류와 수정 기록)

## 1단계: 뼈대와 인코더
- 작성: `asm.py` (레지스터 표, 인코더 R/I/S/B/U/J, R-type 18개 표, `encode_line`), `tests/test_encoders.py`
- 검증: PDF 정답값 5개(sw, beq, lui, nop, j)와 llvm-mc 대비 R-type 18개. 결과는 `logs/step1_test_encoders.txt`
- 결과: 9개 테스트 모두 통과. 이 단계에서 발견한 오류는 없었다.

## 2단계: I / S / B / U 명령 붙이기
- 작성: `encode_line` 에 I-type 연산·시프트·로드·jalr, S-type, B-type(숫자 오프셋만), U-type 추가. `tests/test_step2.py`
- 검증: llvm-mc 로 46개 명령 + 분기 6종 x 오프셋 10개 비교, 오류 케이스(범위 초과, 잘못된 레지스터, 피연산자 개수, 분기 홀수/거리)
- 오류 1: 첫 실행에서 테스트 6개 실패 (`logs/step2_test_first_run.txt`).
  원인은 어셈블러가 아니라 테스트 코드였다. 분기 테스트가 뒤로 가는 분기와 `.skip` 크기를 잘못 만들었고(음수 `.skip`, 불필요한 중복 분기), llvm-mc 가 소스를 거부했다.
  수정: 앞/뒤 분기 소스를 만드는 `branch_source()` 로 분리해 다시 작성.
- 정리: 테스트의 파일 핸들 경고(ResourceWarning)를 `with open` 으로 수정.
- 결과: 어셈블러 코드는 수정 없이 llvm-mc 와 모두 일치 (`logs/step2_test_final.txt`).

## 3단계: 라벨, two-pass, 지시어, 가상 명령, 출력 (대화에서 정한 설계 반영)
- 설계 결정(대화 기록):
  - 심볼은 두 테이블: `consts`(.equ + 미리 정의 심볼, 이름 -> 정수)와 `labels`(이름 -> (영역, 오프셋)). Pass 1 이 끝나 영역 시작 주소가 정해지면 절대 주소로 변환.
  - `.equ` 는 Pass 1 전에 먼저 훑어서 확정(사용이 정의보다 앞서도 됨). 라벨이나 `.`에 의존하는 `.equ` 는 배치 후 계산하고, 그 값을 쓰는 `li` 는 항상 2명령으로 잡는다.
  - `li` 크기: 값이 상수로 확정되고 12비트에 들어가면 4바이트, 아니면 8바이트. `la` 는 항상 8바이트.
- 작성: `asm.py` 전체(수식 계산기, 지역 라벨, `%hi/%lo/%pcrel_*`, 지시어, 가상 명령, bin/lst), `examples/00_walkthrough.s`, `examples/01_switch_led.s`, `tests/test_assembler.py`, `tests/test_crosscheck.py`
- 오류 2: 테스트 3개 실패 (`test_assembler`). 어셈블러가 아니라 테스트 코드 문제였다.
  - 기대값을 잘못 적은 assert 두 개를 고침. (text 크기, la 포함 파일 크기)
  - 경고 문구에 '정렬' 이 없어서 테스트가 경고를 못 찾음 -> 경고 문구를 "정렬이 안 된 주소" 로 수정(어셈블러 쪽 수정).
- 오류 3: unicorn 실행 테스트에서 실패 17개, 모두 음수 입력을 쓰는 rem/div/mulh 계열 (`logs/step3_crosscheck_first_run.txt`).
  원인은 테스트 헬퍼 `s32()` 가 음수 파이썬 정수를 먼저 32비트로 자르지 않아 기대값이 틀린 것. 어셈블러가 만든 기계어는 에뮬레이터에서 올바르게 동작했다.
  수정: `s32()` 에서 `& 0xFFFFFFFF` 를 먼저 적용 -> 모두 통과 (`logs/step3_crosscheck_second_run.txt`).
- 검증 결과: 전체 테스트 통과 (`logs/step3_all_tests.txt`)
  - PDF 19쪽 리스팅의 기계어 11개와 일치, PDF 16쪽 데이터 배치(0x10030~0x10047)와 일치
  - llvm-mc 와 `.text` 66개 명령(분기·점프·CSR·가상 명령 포함), `.data` 지시어 바이트가 동일
  - unicorn(RISC-V 에뮬레이터) 실행: li 값 18개, 합계 루프+la/lw/sw, 재귀 factorial(call/ret/스택), M 확장 8종 x 8쌍(0으로 나눔·오버플로 포함), 로드/스토어 폭과 부호 확장, 분기와 slt 계열

## 4단계: 수업 예제 4개 검증 (사용자가 올린 asm_example1~4.s)
- 파일: `examples/02_stopwatch.s`, `03_reaction.s`, `04_bouncing_ball.s`, `05_command_shell.s` (원본 그대로 복사)
- 어셈블: 4개 모두 오류·경고 없이 통과. text/data 크기: 680+28, 664+124, 800+84, 1916+460 바이트.
- 정적 검사 (`tools/static_check.py`, capstone 사용, `logs/step4_static_check.txt`):
  명령 1015개가 모두 디코딩되고, 분기/점프 목적지 195개가 전부 라벨 주소와 일치.
- 동적 검사 (`tests/test_examples.py`): unicorn 에뮬레이터에 LEDR/HEX/KEY/SW/타이머/JTAG UART/mtime/VGA 버퍼를 메모리 훅으로 붙여 실행.
  인터럽트는 걸 수 없어서 mcause 를 직접 써 넣고 핸들러를 호출하는 방식.
- 오류 4: 첫 실행에서 테스트 6개 실패 (`logs/step4_examples_first_run.txt`). 어셈블러 문제는 없었고 전부 테스트 환경 문제였다.
  1. 공 튀기기: KEY Edgecapture 를 일반 메모리로 흉내 내서, 프로그램이 0xF 를 써도 0 이 되지 않아 매 프레임 버튼이 눌린 것으로 읽혔다
     (튕긴 횟수가 계속 0 으로 리셋). 실제 장치처럼 '1 을 쓰면 그 비트가 지워지는' 모델로 수정.
  2. 핸들러를 두 번째로 호출할 때 UC_ERR_EXCEPTION: 첫 mret 이 mstatus.MPP=0(사용자 모드)로 복귀시켜 이후 csrr 가 불법 명령이 됨.
     실제 CPUlator 는 트랩 때 M 모드를 유지하므로, 트랩 전에 mstatus.MPP=M 으로 설정하도록 수정.
  3. `mie` 를 읽으면 0: unicorn 이 로컬 인터럽트 비트(16 이상)를 저장하지 않는 에뮬레이터 한계. `csrs mie, t0` 직전의 t0 값(0x50000)으로 확인하도록 수정.
  4. 프롬프트 개수 세기가 틀렸음(`"> "` 가 설명 문자열에도 있음). 줄 처음의 `"\n> "` 로 세도록 수정.
- 결과: 전체 테스트 통과 (`logs/step4_all_tests.txt`).
  - 스톱워치: 초기화 시 타이머·KEY·HEX 레지스터 값, 10ms 인터럽트 100번에 1초 증가, 99:59.99 다음 00:00.00, KEY0 시작/정지·KEY1 리셋, 핸들러가 스택 원상복구.
  - 반응 속도: 측정값이 mtime 로그에서 계산한 기대값과 같음(터미널 출력과 HEX 모두), 너무 일찍 누르면 FAIL 표시.
  - 공 튀기기: 400프레임 동안 위치 범위 유지, 벽 충돌 카운트 증가, 마지막 공의 픽셀 색, 문자 버퍼 텍스트와 4자리 카운트.
  - 명령 해석기: HELP/LED/HEX/SW/TIMER/알 수 없는 명령/백스페이스, 보조 함수(PARSE_NUMBER, HEX_DIGIT, STR_EQ), 타이머 핸들러의 LED9 토글.
- 관찰: 예제 4개는 PDF '구현 제외' 항목 중 수식(`1 << IRQ_TIMER`, `SCREEN_H * 512 / 4`, `-'0'`, `-'a' + 10`)을 쓴다.
  이 어셈블러의 수식 계산기가 필요했던 부분이다. 또 모든 서브루틴 호출이 `jal label` + `ret` 이라서,
  `jal label` 이 `jal ra, label` 이어야 한다는 판단(PDF 표의 `a0` 는 오타)이 맞다는 근거가 되었다.

## 5단계: 56개 명령 커버리지 + 빠진 명령 찾기
- 질문: "56개 전부 어셈블되는 테스트가 있나? 빠진 명령은 어떻게 찾나?"
- `tests/test_coverage.py`: PDF 표에서 옮겨 적은 56개 실제 명령, 가상 명령 표, CSR 9개, 지시어 13개 이름을 각각 어셈블 -> llvm 디코더(`-M no-aliases`)가 그 명령으로 읽는지 확인. 개수도 assert.
- `tools/find_missing.py`: opcode x funct3 x funct7 전체(52224개)를 llvm 으로 디코드해 "RISC-V 가 아는 명령 집합"을 만들고, 우리 어셈블러가 모르는 것을 출력.
- 발견/수정:
  1. find_missing 첫 실행에서 `fence` 가 '우리만 아는 것'으로 나옴 -> 스윕이 rd/rs1 != 0 만 넣어서였음. rd=rs1=0 스윕 추가.
  2. `fence.i`, `fence.tso` 가 '설명 안 되는 누락'으로 표시 -> PDF 18쪽이 fence.i 를 제외하므로 OUT_OF_SCOPE 에 사유와 함께 등록.
  3. 가상 명령 개수: PDF 표지는 20개, 11쪽 표의 이름은 21개 -> 21개 모두 구현, 테스트에 주석으로 기록.
- 결과: 누락 없음 (미지원은 sret, sfence.vma, dret, fence.i, fence.tso 뿐이며 전부 PDF 제외 대상). 전체 테스트 로그: logs/step5_all_tests.txt

## 6단계: 오류 시 낡은 출력 처리
- 질문: "오류가 있으면 prog.bin 이 안 만들어지는데, 예전 prog.bin 이 남아 있으면?"
- 문제: 기존 코드는 오류 때 새 .bin 을 안 만들 뿐 옛 .bin/.lst 는 그대로 둠 -> 오류를 놓치면 옛 이미지를 CPUlator 에 올리게 됨.
- 수정: 오류 시 이전 .bin/.lst 삭제 후 알림, 삭제 실패 시 "낡았으니 쓰지 말 것" 경고. 출력은 임시 파일에 쓴 뒤 교체(atomic).
- 테스트: tests/test_stale_output.py (3개). 전체 로그 logs/step6_all_tests.txt
