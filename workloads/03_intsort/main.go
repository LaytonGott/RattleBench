package main

import (
	"fmt"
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

func insertionSort(a []uint64, lo, hi int) {
	for i := lo + 1; i < hi; i++ {
		key := a[i]
		j := i
		for j > lo && a[j-1] > key {
			a[j] = a[j-1]
			j--
		}
		a[j] = key
	}
}

func siftDown(a []uint64, lo, length, root int) {
	for {
		left := 2*root + 1
		if left >= length {
			break
		}
		largest := left
		right := left + 1
		if right < length && a[lo+right] > a[lo+left] {
			largest = right
		}
		if a[lo+root] >= a[lo+largest] {
			break
		}
		a[lo+root], a[lo+largest] = a[lo+largest], a[lo+root]
		root = largest
	}
}

func heapSort(a []uint64, lo, hi int) {
	length := hi - lo
	if length <= 1 {
		return
	}
	for start := length / 2; start > 0; {
		start--
		siftDown(a, lo, length, start)
	}
	for end := length; end > 1; {
		end--
		a[lo], a[lo+end] = a[lo+end], a[lo]
		siftDown(a, lo, end, 0)
	}
}

func medianOfThree(a []uint64, lo, mid, hi int) uint64 {
	if a[mid] < a[lo] {
		a[lo], a[mid] = a[mid], a[lo]
	}
	if a[hi] < a[lo] {
		a[lo], a[hi] = a[hi], a[lo]
	}
	if a[hi] < a[mid] {
		a[mid], a[hi] = a[hi], a[mid]
	}
	return a[mid]
}

func introsortImpl(a []uint64, lo, hi int, depthLimit uint32) {
	for hi-lo > 16 {
		if depthLimit == 0 {
			heapSort(a, lo, hi)
			return
		}
		depthLimit--

		mid := lo + (hi-lo)/2
		pivot := medianOfThree(a, lo, mid, hi-1)

		i := lo
		j := hi - 1
		for {
			for a[i] < pivot {
				i++
			}
			for a[j] > pivot {
				j--
			}
			if i >= j {
				break
			}
			a[i], a[j] = a[j], a[i]
			i++
			j--
		}
		split := j + 1

		if split-lo < hi-split {
			introsortImpl(a, lo, split, depthLimit)
			lo = split
		} else {
			introsortImpl(a, split, hi, depthLimit)
			hi = split
		}
	}
	insertionSort(a, lo, hi)
}

func introsort(a []uint64) {
	n := len(a)
	if n <= 1 {
		return
	}
	var depthLimit uint32 = 0
	for x := n; x > 1; x >>= 1 {
		depthLimit++
	}
	introsortImpl(a, 0, n, depthLimit*2)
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
	introsort(data)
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
	fmt.Println("WORKLOAD=03_intsort")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", melem)
	fmt.Println("THROUGHPUT_UNIT=Melem/s")
	fmt.Printf("SORTED_OK=%d\n", okInt)
	fmt.Printf("CHECKSUM=%016x:%d\n", hash, okInt)
}
