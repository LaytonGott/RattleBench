package main

import (
	"fmt"
	"time"
)

const N = 896

func splitmix64(state *uint64) uint64 {
	*state += 0x9e3779b97f4a7c15
	z := *state
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	z = (z ^ (z >> 27)) * 0x94d049bb133111eb
	return z ^ (z >> 31)
}

func randF64(state *uint64) float64 {
	r := float64(splitmix64(state) >> 11)
	return (r*(1.0/9007199254740992.0))*2.0 - 1.0
}

func matmulIKJ(a, b, c []float64, n int) {
	for i := 0; i < n; i++ {
		rowI := i * n
		for k := 0; k < n; k++ {
			aik := a[rowI+k]
			rowK := k * n
			for j := 0; j < n; j++ {
				c[rowI+j] += aik * b[rowK+j]
			}
		}
	}
}

func main() {
	total := N * N
	var rng uint64 = 0x123456789abcdef0
	a := make([]float64, total)
	b := make([]float64, total)
	c := make([]float64, total)

	for i := 0; i < total; i++ {
		a[i] = randF64(&rng)
		b[i] = randF64(&rng)
	}

	t0 := time.Now()
	matmulIKJ(a, b, c, N)
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	trace := 0.0
	frobSq := 0.0
	for i := 0; i < N; i++ {
		trace += c[i*N+i]
	}
	for i := 0; i < total; i++ {
		v := c[i]
		frobSq += v * v
	}

	flops := 2.0 * float64(N) * float64(N) * float64(N)
	gflops := flops / float64(elapsedNs)

	fmt.Println("WORKLOAD=01_matmul")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", gflops)
	fmt.Println("THROUGHPUT_UNIT=GFLOP/s")
	fmt.Printf("TRACE=%.12f\n", trace)
	fmt.Printf("FROB_SQ=%.12f\n", frobSq)
	fmt.Printf("CHECKSUM=%.6f:%.6f\n", trace, frobSq)
}
