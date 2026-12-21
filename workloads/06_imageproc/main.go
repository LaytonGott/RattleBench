package main

import (
	"fmt"
	"os"
	"time"
)

const (
	WIDTH  = 1024
	HEIGHT = 1024
	PASSES = 6
)

func splitmix64(state *uint64) uint64 {
	*state += 0x9e3779b97f4a7c15
	z := *state
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	z = (z ^ (z >> 27)) * 0x94d049bb133111eb
	return z ^ (z >> 31)
}

func clampU8(v int32) byte {
	if v < 0 {
		return 0
	}
	if v > 255 {
		return 255
	}
	return byte(v)
}

func clampCoord(v, maxV int32) int {
	if v < 0 {
		return 0
	}
	if v >= maxV {
		return int(maxV - 1)
	}
	return int(v)
}

func isqrtU32(n uint32) uint32 {
	if n == 0 {
		return 0
	}
	x := n
	y := (x + 1) / 2
	for y < x {
		x = y
		y = (x + n/x) / 2
	}
	return x
}

func generateImage() []byte {
	img := make([]byte, WIDTH*HEIGHT*3)
	var rng uint64 = 0x20261219abcd0001
	for y := 0; y < HEIGHT; y++ {
		for x := 0; x < WIDTH; x++ {
			fx := int64(x) - 512
			fy := int64(y) - 512
			dist2 := fx*fx + fy*fy
			r := int32((x*200)/WIDTH) + int32((y*40)/HEIGHT)
			g := int32((y*170)/HEIGHT) + 40
			b := int32(220 - (x*130)/WIDTH)

			if dist2 < 260*260 && dist2 > 210*210 {
				r, g, b = 245, 195, 70
			} else if dist2 < 140*140 {
				r, g, b = 42, 160, 185
			}
			if x > 110 && x < 340 && y > 120 && y < 380 {
				r, g, b = 218, 78, 56
			}
			if y > 760 && y < 920 && x > 120 && x < 904 {
				if ((x/24)+(y/24))%2 == 0 {
					r, g, b = 235, 232, 226
				} else {
					r, g, b = 28, 34, 46
				}
			}
			noise := int32(splitmix64(&rng)&15) - 7
			idx := (y*WIDTH + x) * 3
			img[idx] = clampU8(r + noise)
			img[idx+1] = clampU8(g + noise)
			img[idx+2] = clampU8(b + noise)
		}
	}
	return img
}

func processPipeline(src, tmp, blur, luma, dst []byte) uint64 {
	w := int32(WIDTH)
	h := int32(HEIGHT)

	for y := 0; y < HEIGHT; y++ {
		row := y * WIDTH
		for x := 0; x < WIDTH; x++ {
			xi := int32(x)
			x0 := clampCoord(xi-2, w)
			x1 := clampCoord(xi-1, w)
			x2 := x
			x3 := clampCoord(xi+1, w)
			x4 := clampCoord(xi+2, w)
			for ch := 0; ch < 3; ch++ {
				s := uint32(src[(row+x0)*3+ch]) +
					4*uint32(src[(row+x1)*3+ch]) +
					6*uint32(src[(row+x2)*3+ch]) +
					4*uint32(src[(row+x3)*3+ch]) +
					uint32(src[(row+x4)*3+ch])
				tmp[(row+x)*3+ch] = byte((s + 8) >> 4)
			}
		}
	}

	for y := 0; y < HEIGHT; y++ {
		yi := int32(y)
		r0 := clampCoord(yi-2, h) * WIDTH
		r1 := clampCoord(yi-1, h) * WIDTH
		r2 := y * WIDTH
		r3 := clampCoord(yi+1, h) * WIDTH
		r4 := clampCoord(yi+2, h) * WIDTH
		for x := 0; x < WIDTH; x++ {
			for ch := 0; ch < 3; ch++ {
				s := uint32(tmp[(r0+x)*3+ch]) +
					4*uint32(tmp[(r1+x)*3+ch]) +
					6*uint32(tmp[(r2+x)*3+ch]) +
					4*uint32(tmp[(r3+x)*3+ch]) +
					uint32(tmp[(r4+x)*3+ch])
				blur[(r2+x)*3+ch] = byte((s + 8) >> 4)
			}
		}
	}

	for i := 0; i < WIDTH*HEIGHT; i++ {
		r := uint32(blur[i*3])
		g := uint32(blur[i*3+1])
		b := uint32(blur[i*3+2])
		luma[i] = byte((77*r + 150*g + 29*b) >> 8)
	}

	var edgeSum uint64 = 0
	for y := 0; y < HEIGHT; y++ {
		yi := int32(y)
		ym := clampCoord(yi-1, h) * WIDTH
		yc := y * WIDTH
		yp := clampCoord(yi+1, h) * WIDTH
		for x := 0; x < WIDTH; x++ {
			xi := int32(x)
			xm := clampCoord(xi-1, w)
			xp := clampCoord(xi+1, w)

			tl := int32(luma[ym+xm])
			tc := int32(luma[ym+x])
			tr := int32(luma[ym+xp])
			ml := int32(luma[yc+xm])
			mr := int32(luma[yc+xp])
			bl := int32(luma[yp+xm])
			bc := int32(luma[yp+x])
			br := int32(luma[yp+xp])

			gx := -tl + tr - 2*ml + 2*mr - bl + br
			gy := -tl - 2*tc - tr + bl + 2*bc + br
			magSq := uint32(gx*gx + gy*gy)
			mag := int32(isqrtU32(magSq))
			if mag > 255 {
				mag = 255
			}
			edgeSum += uint64(mag)

			idx := (yc + x) * 3
			edgeBoost := mag / 2
			dst[idx] = clampU8(int32(blur[idx]) + edgeBoost)
			dst[idx+1] = clampU8(int32(blur[idx+1]) + (edgeBoost*3)/4)
			dst[idx+2] = clampU8(int32(blur[idx+2]) - edgeBoost/3)
		}
	}
	return edgeSum
}

func fnv1aBytes(data []byte) uint64 {
	var h uint64 = 0xcbf29ce484222325
	for i := 0; i < len(data); i++ {
		h ^= uint64(data[i])
		h *= 0x100000001b3
	}
	return h
}

func writePPM(path string, pixels []byte) {
	header := fmt.Sprintf("P6\n%d %d\n255\n", WIDTH, HEIGHT)
	out := make([]byte, 0, len(header)+len(pixels))
	out = append(out, header...)
	out = append(out, pixels...)
	if err := os.WriteFile(path, out, 0644); err != nil {
		panic(err)
	}
}

func main() {
	dumpIn := ""
	dumpOut := ""
	args := os.Args
	for i := 1; i+1 < len(args); i++ {
		if args[i] == "--dump-in" {
			dumpIn = args[i+1]
			i++
		} else if args[i] == "--dump-out" {
			dumpOut = args[i+1]
			i++
		}
	}

	img := generateImage()
	src := make([]byte, len(img))
	copy(src, img)
	tmp := make([]byte, WIDTH*HEIGHT*3)
	blur := make([]byte, WIDTH*HEIGHT*3)
	luma := make([]byte, WIDTH*HEIGHT)
	dst := make([]byte, WIDTH*HEIGHT*3)
	var totalEdgeSum uint64 = 0

	t0 := time.Now()
	for p := 0; p < PASSES; p++ {
		totalEdgeSum += processPipeline(src, tmp, blur, luma, dst)
		src, dst = dst, src
	}
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	checksum := fnv1aBytes(src)
	if dumpIn != "" {
		writePPM(dumpIn, img)
	}
	if dumpOut != "" {
		writePPM(dumpOut, src)
	}

	mpixPerSec := float64(WIDTH*HEIGHT*PASSES) * 1000.0 / float64(elapsedNs)
	fmt.Println("WORKLOAD=06_imageproc")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", mpixPerSec)
	fmt.Println("THROUGHPUT_UNIT=Mpix/s")
	fmt.Printf("EDGE_SUM=%d\n", totalEdgeSum)
	fmt.Printf("CHECKSUM=%016x:%d\n", checksum, totalEdgeSum)
}
