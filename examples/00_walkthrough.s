# 설명에 쓴 작은 예제 (docs 의 손계산과 비교)
.equ LEDR, 0xFF200000
.text
_start: li t0, LEDR
        li t1, 5
loop:   sw t1, 0(t0)
        j loop
.data
count:  .word 7
