# PDF 21쪽 예제: 스위치 -> LED, 카운터 증가
.equ LEDR, 0xFF200000
.equ SW,   0xFF200040
.globl _start
.text
_start: li sp, _stack_top
        li s0, SW
        li s1, LEDR
        la s2, count
main:   lw a0, 0(s0)        # 스위치
        call show
        lw t0, 0(s2)
        addi t0, t0, 1
        sw t0, 0(s2)        # count++
        j main
show:   sw a0, 0(s1)        # LED 출력
        ret
.data
count:  .word 0
