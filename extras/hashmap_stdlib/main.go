package main

import (
	"fmt"
	"time"
)

const N = 800000

func splitmix64(x uint64) uint64 {
	x += 0x9e3779b97f4a7c15
	x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9
	x = (x ^ (x >> 27)) * 0x94d049bb133111eb
	return x ^ (x >> 31)
}

func main() {
	keys := make([]uint64, N)
	reinsertKeys := make([]uint64, N/2)
	lookup1 := make([]uint64, N*2)
	lookup2 := make([]uint64, N*2)

	for i := 0; i < N; i++ {
		keys[i] = splitmix64(uint64(i)) & 0xFFFFFFFFFFFFFFFE
	}
	for i := 0; i < N/2; i++ {
		reinsertKeys[i] = splitmix64(uint64(N+i)) & 0xFFFFFFFFFFFFFFFE
	}
	for i := 0; i < N*2; i++ {
		r := splitmix64(uint64(2*N + i))
		if (i & 1) == 0 {
			lookup1[i] = keys[r%uint64(N)]
		} else {
			lookup1[i] = r & 0xFFFFFFFFFFFFFFFE
		}
	}
	for i := 0; i < N*2; i++ {
		r := splitmix64(uint64(5*N + i))
		if (i & 1) == 0 {
			lookup2[i] = keys[r%uint64(N)]
		} else {
			lookup2[i] = reinsertKeys[r%uint64(N/2)]
		}
	}

	t0 := time.Now()
	m := make(map[uint64]uint64)
	var acc uint64 = 0

	for i := 0; i < N; i++ {
		m[keys[i]] = uint64(i) ^ 0xA5A55A5A
	}
	for i := 0; i < N*2; i++ {
		if v, ok := m[lookup1[i]]; ok {
			acc += v
		}
	}
	for i := 0; i < N; i += 2 {
		if _, ok := m[keys[i]]; ok {
			delete(m, keys[i])
			acc += 1
		}
	}
	for j := 0; j < N/2; j++ {
		m[reinsertKeys[j]] = uint64(j) * 31
	}
	for j := 0; j < N*2; j++ {
		if v, ok := m[lookup2[j]]; ok {
			acc += v
		}
	}
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	totalOps := float64(N + 2*N + N/2 + N/2 + 2*N)
	mops := totalOps * 1000.0 / float64(elapsedNs)

	fmt.Println("WORKLOAD=extra_hashmap_stdlib")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", mops)
	fmt.Println("THROUGHPUT_UNIT=Mops/s")
	fmt.Printf("FINAL_LEN=%d\n", len(m))
	fmt.Printf("CHECKSUM=%016x:%d\n", acc, len(m))
}
