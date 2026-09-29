# Linking, loading, and the stack frame

Source: Bryant & O'Hallaron, *CS:APP* 2nd ed., Ch. 7 (7.1-7.12), 3.7.1 (stack frames),
3.12 (out-of-bounds writes), 9.4 (why the memory image is uniform).

This is the mental model for everything between "the build succeeded" and "line 1 runs".
Four layers, each with its own class of error - and the layer decides the fix:

1. **Compile** - the compiler driver runs the preprocessor, the compiler, and the assembler
   (7.1). Errors here are about code.
2. **Link** - `ld` combines relocatable object files into an executable, resolving symbols
   against the definitions it can see, and *static* libraries are searched in link-line
   order, in one pass (7.2, 7.6.3). Errors here are about symbols and libraries.
3. **Load** - `execve` invokes the loader, which copies the segments into memory and jumps
   to the entry point (7.9). Shared libraries are mapped and linked at run time by the
   dynamic linker (7.10); errors here are about paths, relocations, and PIC.
4. **Run** - frames, registers, and the stack. Errors here are about memory written where
   it should not have been.

The run-time memory image (7.9, 9.4): the code segment starts at a fixed low address
(`0x08048000` for 32-bit, `0x400000` for 64-bit - the book gives both), data follows, the
heap grows up through `malloc`, the stack starts at the largest legal user address and grows
**down**, a segment is reserved for shared libraries, and the kernel occupies the top. The
uniformity is deliberate: it is why a linker can produce an executable independent of where
it will actually live in physical memory (9.4).

The stack frame (3.7.1): the stack carries arguments, the return address (pushed by the
call), saved register values, and locals that cannot live in registers - locals whose address
is taken, arrays and structs, and spill when registers run out. In the book's IA32 model a
frame pointer and a stack pointer delimit the frame; the 64-bit model is treated in 3.13.
An out-of-bounds write on a stack buffer overwrites exactly this structure, which is why the
symptom (a crash at an address that looks like a return, in a function you did not edit)
shows up far from the bug (3.12).

## Decision rules

1. **If the error is `undefined reference to X` and the definition is "obviously in the
   build", it is link-line order, not a missing file.** Static libraries are resolved in one
   left-to-right pass, so a library that supplies a symbol must appear *after* the object
   that needs it (7.6.3). Reorder; do not add `-l` twice or rewrite the code.
2. **If the error is `multiple definition of X`,** it is symbol resolution: two strong
   definitions, or a definition in a header. Fix the definition's linkage (7.6.1), not the
   call site.
3. **If the failure is at load time** - `cannot open shared object file`, `relocation
   R_X86_64_32S ... can not be used when making a shared object`, or a crash before `main` -
   the compiler already succeeded. The fix is in the loader layer: the library path or rpath,
   `-fPIC` for a shared object, `ldconfig`, or a PIE/relocation mismatch (7.10, 7.12). Read
   rule 3 before you touch a line of source.
4. **If a program works on the build host and dies elsewhere with a loader error, the missing
   piece is on the load path** (`ldd`/`readelf -d`, `LD_LIBRARY_PATH`, rpath), not in the
   code. Same rule as 3, different host.
5. **If a segfault's faulting address is 0 or the saved return address looks like data,
   suspect the frame, not the source line** (3.7.1, 3.12). Find which stack buffer was
   written past its bound; the crash site is usually a caller.
6. **If a stack overflow arrives as SIGSEGV, compare the frame size on the recursion path
   with the thread stack size** (a thread's default stack, or `ulimit -s`, is the budget).
   The fix is the recursion's frame or the stack size, not the faulting instruction.
7. **If you must read a crash trace, place the address in the memory image first** - text,
   data, heap, or stack - using the image above. That one step separates "bad code" from
   "bad pointer" from "corrupted return address".
8. **If a binary is huge purely because of a static library, dynamic linking is the lever:**
   shared objects are loaded at run time and shared by all processes, and the book's own
   motivation is that `printf`/`scanf` code would otherwise be duplicated in the text segment
   of every one of 50-100 running processes (7.10).
