package main

import (
	"fmt"
	"slices"
	"time"
)

const N = 3000000

func splitmix64(state *uint64) uint64 {
	*state += 0x9e3779b97f4a7c15
	z := *state
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	z = (z ^ (z >> 27)) * 0x94d049bb133111eb
	return z ^ (z >> 31)
}

func main() {
	var rng uint64 = 0xdeadbeefcafebabe
	data := make([]uint64, N)

	half := N / 2
	threeQuarter := (N * 3) / 4
	for i := 0; i < half; i++ {
		data[i] = splitmix64(&rng)
	}
	for i := half; i < threeQuarter; i++ {
		data[i] = uint64(i) * 17
	}
	for k := 0; k < N/40; k++ {
		i := half + int(splitmix64(&rng)%uint64(threeQuarter-half))
		j := half + int(splitmix64(&rng)%uint64(threeQuarter-half))
		data[i], data[j] = data[j], data[i]
	}
	for i := threeQuarter; i < N; i++ {
		data[i] = splitmix64(&rng) & 0xff
	}

	t0 := time.Now()
	slices.Sort(data)
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	sortedOk := true
	var hash uint64 = 0xcbf29ce484222325
	for i := 0; i < N; i++ {
		if i > 0 && data[i] < data[i-1] {
			sortedOk = false
		}
		hash ^= data[i]
		hash *= 0x100000001b3
	}

	okInt := 0
	if sortedOk {
		okInt = 1
	}
	melem := float64(N) * 1000.0 / float64(elapsedNs)
	fmt.Println("WORKLOAD=extra_sort_stdlib")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", melem)
	fmt.Println("THROUGHPUT_UNIT=Melem/s")
	fmt.Printf("SORTED_OK=%d\n", okInt)
	fmt.Printf("CHECKSUM=%016x:%d\n", hash, okInt)
}
