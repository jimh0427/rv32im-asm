# RV32IM 최소 기능 어셈블러 (Python)

RISC-V RV32IM + Zicsr/기계 모드 어셈블리(`.s`)를 기계어 `prog.bin`으로 바꾸는 two-pass 어셈블러입니다.
Python 3 표준 라이브러리만 쓰는 단일 파일 `asm.py`입니다. 실행 대상은 CPUlator `rv32-de10-lite`이고 이미지는 `0x00010000`에 올립니다.

## 사용법

```
python3 asm.py prog.s              # prog.bin, prog.lst 생성
python3 asm.py prog.s -o out.bin   # 출력 경로 지정
python3 asm.py prog.s --no-lst     # .lst 생략
```

- 성공하면 `text 크기 + data 크기`와 파일 크기를 출력합니다.
- 오류가 있으면 `파일:줄: error: 메시지`와 해당 소스 줄을 모두 출력하고 종료 코드 1로 끝납니다. 이때 `.bin`은 만들지 않으며, 이전 실행에서 남은 `.bin`/`.lst`는 삭제합니다(낡은 이미지를 올리는 사고 방지).
- 경고(`.half/.word` 정렬 불일치 등)는 stderr에 출력되고 어셈블은 계속됩니다.

## 출력 형식

- `prog.bin`: text, 16바이트 정렬 패딩(0), data 순서의 raw binary입니다. `.bss`는 파일에 없습니다.
- `prog.lst`: 주소, 기계어, 소스, 심볼 테이블이 들어간 리스팅입니다.
- 미리 정의된 심볼: `TEXT_START=0x00010000`, `_data_start`, `_bss_start`, `_bss_end`, `_stack_top=0x00040000`.

## 구현 범위

| 구분 | 내용 |
|---|---|
| CPU 명령 56개 | RV32I 40, M 8, Zicsr 6 + `mret`, `wfi`. `ecall`, `ebreak`, `fence` 포함 |
| 가상 명령 | `li la mv nop not neg j jr jal call ret beqz bnez bgt ble bgtu bleu csrr csrw csrsi csrci` (PDF 표의 21개 이름 전부) |
| 지시어 | `.text .data .bss .globl .global .equ .byte .half .word .ascii .asciz .space .align` |
| 추가 지원 | 수식(`+ - * / % << >> & \| ^ ~`, 괄호, 문자 상수), `%hi/%lo/%pcrel_hi/%pcrel_lo`, 지역 라벨 `1b/1f`, `.set .string .zero .skip .balign .p2align`, `tail lla seqz snez blez bgtz bltz bgez` 등 |
| 미지원(오류로 알림) | `fence.i`, `sret`, `sfence.vma`, 부동소수점/원자/압축 명령, `.dword .float .org .include .macro .comm .type` |

### 설계 요약

1. **Pass 1**: 줄을 읽어 각 명령/지시어의 크기를 계산하고 라벨을 (영역, 오프셋)으로 저장합니다. `.equ`는 따로 미리 읽어 상수 테이블에 둡니다. 라벨에 의존하는 `.equ`는 배치 후에 계산합니다.
2. **배치**: `_data_start = align16(text_end)`, `_bss_start = align16(data_end)`로 정하고 라벨을 절대 주소로 바꿉니다.
3. **Pass 2**: 확정된 주소로 인코딩합니다. 분기와 점프는 `목적지 - PC`로 계산하고 범위와 정렬을 검사합니다.

주요 규칙: `li`는 12비트에 들어가면 1명령, 아니면 `lui+addi` 2명령입니다. `la`는 항상 `auipc+addi` 2명령(PC 상대)입니다. `call`은 `jal ra` 1명령이고, `jal label`은 `jal ra, label`로 처리합니다(PDF 표의 `a0`은 오타로 보고 예제와 맞췄습니다). `+8`, `-4` 같은 부호 붙은 숫자 분기 피연산자는 상대 오프셋입니다.

## 저장소 구성

```
asm.py                 어셈블러 본체 (단일 파일)
examples/              00 손계산 예제, 01 PDF 예제, 02~05 수업 예제 4개 (.s / .bin / .lst)
tests/                 단위·교차검증·예제 실행·커버리지 테스트 (70개)
tools/static_check.py  capstone 정적 디코드 검사
tools/find_missing.py  디코더 전수 조사로 빠진 명령 찾기
docs/PROMPTS.md        AI에게 준 프롬프트 기록
docs/DEVLOG.md         단계별 개발·오류·수정 기록
docs/VERIFICATION.md   검증 방법과 결과
logs/                  실제 테스트 실행 출력
```

## 테스트 실행

```
pip install capstone unicorn            # 교차검증용 (없으면 해당 테스트가 실패할 수 있음)
sudo apt install llvm                   # llvm-mc
python3 -m unittest tests.test_encoders tests.test_step2 tests.test_assembler \
    tests.test_crosscheck tests.test_examples tests.test_coverage tests.test_stale_output
python3 tools/static_check.py
python3 tools/find_missing.py
```

## CPUlator에서 직접 확인하기

1. `https://cpulator.01xz.net/?sys=rv32-de10-lite` 를 엽니다.
2. `python3 asm.py examples/02_stopwatch.s` 로 `.bin`을 만듭니다.
3. CPUlator의 메모리 파일 불러오기 기능으로 `.bin`을 주소 `0x00010000`에 올리고 PC를 `0x10000`으로 둡니다. (메뉴 이름과 화면 구성은 CPUlator 버전에 따라 다를 수 있고, 이 단계는 아직 직접 확인하지 못했습니다.)
4. Disassembly 창의 기계어가 `.lst`의 두 번째 열과 같은지 비교하고 실행합니다.
