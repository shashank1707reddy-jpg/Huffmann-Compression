# Advanced Huffman Compression System

A complete text file compression/decompression system built in pure C,
implementing the full Huffman Coding algorithm with file analysis,
ASCII tree visualization, and compression statistics.

## Build Instructions

### Linux / macOS
```bash
gcc -Wall -std=c99 main.c huffman.c compression.c file_handler.c -o huffman_project -lm
./huffman_project